import base64
import hashlib
import hmac
import json
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa, utils
from fastapi import APIRouter
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from sqlalchemy.engine import URL

from app.api.auth import (
    JWKS_CACHE_TTL_SECONDS,
    JWKS_MIN_REFRESH_INTERVAL_SECONDS,
    JWT_AUDIENCE,
    JWT_ISSUER,
    PUBLIC_API_ENDPOINTS,
)
from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.settings import DatabaseSettings


class _FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self._lock = threading.Lock()
        self._now = start

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds


@dataclass(frozen=True)
class _SigningKey:
    kid: str
    private_key: ec.EllipticCurvePrivateKey

    @classmethod
    def generate(cls, kid: str) -> "_SigningKey":
        private_key = ec.generate_private_key(ec.SECP256R1())
        return cls(kid=kid, private_key=private_key)

    def public_jwk(self, **overrides: Any) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        jwk: dict[str, Any] = {
            **raw,
            "kid": self.kid,
            "alg": "ES256",
            "use": "sig",
            "key_ops": ["verify"],
        }
        jwk.update(overrides)
        return jwk

    def public_pem(self) -> bytes:
        return self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def sign(
        self,
        claims: dict[str, Any],
        *,
        headers: dict[str, Any] | None = None,
        include_kid: bool = True,
    ) -> str:
        jwt_headers: dict[str, Any] = {}
        if include_kid:
            jwt_headers["kid"] = self.kid
        if headers is not None:
            jwt_headers.update(headers)
        return jwt.encode(
            claims,
            self.private_key,
            algorithm="ES256",
            headers=jwt_headers,
        )


def _valid_claims(
    *,
    sub: Any = None,
    email: Any = "alice@example.com",
    iss: Any = JWT_ISSUER,
    aud: Any = JWT_AUDIENCE,
    exp: Any = None,
    nbf: Any = None,
) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": str(uuid.uuid4()) if sub is None else sub,
        "email": email,
        "iss": iss,
        "aud": aud,
        "iat": now,
        "exp": now + 600 if exp is None else exp,
    }
    if nbf is not None:
        claims["nbf"] = nbf
    return claims


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unsigned_jwt(claims: dict[str, Any], *, kid: str) -> str:
    header = {"alg": "none", "typ": "JWT", "kid": kid}
    header_part = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    return f"{header_part}.{payload_part}."


def _hs256_jwt(claims: dict[str, Any], secret: bytes, *, kid: str) -> str:
    header = {"alg": "HS256", "typ": "JWT", "kid": kid}
    header_part = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    signature = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return f"{header_part}.{payload_part}.{_b64url(signature)}"


def _raw_es256_jwt(
    claims: dict[str, Any],
    private_key: ec.EllipticCurvePrivateKey,
    *,
    header: dict[str, Any],
) -> str:
    header_part = _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header_part}.{payload_part}.{_b64url(raw_sig)}"


def _get_closed_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _assert_not_authenticated(response: Any) -> None:
    assert response.status_code == 401
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "not_authenticated"
    assert isinstance(body["message"], str)
    assert body["message"].strip() != ""
    assert body["fields"] == []
    assert response.headers.get("www-authenticate") == "Bearer"


def _assert_service_unavailable(response: Any) -> None:
    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "service_unavailable"
    assert isinstance(body["message"], str)
    assert body["message"].strip() != ""
    assert body["fields"] == []


class _FakeJwksServer:
    def __init__(self, keys: list[dict[str, Any]]) -> None:
        self._lock = threading.Lock()
        self._keys: list[dict[str, Any]] = list(keys)
        self._mode = "ok"
        self._request_count = 0
        self._paths: list[str] = []
        self._stop_event = threading.Event()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with outer._lock:
                    outer._request_count += 1
                    outer._paths.append(self.path)
                    mode = outer._mode
                    keys_snapshot = list(outer._keys)

                if self.path != "/.well-known/jwks.json":
                    self.send_response(404)
                    self.end_headers()
                    return

                if mode == "stall":
                    outer._stop_event.wait(timeout=10.0)
                    return

                if mode == "error_500":
                    body = b'{"error":"boom-secret-detail"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if mode == "invalid_json":
                    body = b"{not valid json"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                payload = [] if mode == "empty" else keys_snapshot
                body = json.dumps({"keys": payload}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def request_count(self) -> int:
        with self._lock:
            return self._request_count

    @property
    def paths(self) -> list[str]:
        with self._lock:
            return list(self._paths)

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._mode = mode

    def set_keys(self, keys: list[dict[str, Any]]) -> None:
        with self._lock:
            self._keys = list(keys)

    def reset_count(self) -> None:
        with self._lock:
            self._request_count = 0

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@contextmanager
def _fake_jwks_server(keys: list[dict[str, Any]]) -> Iterator[_FakeJwksServer]:
    server = _FakeJwksServer(keys)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _make_settings(
    auth_url: str,
    *,
    database_url: URL | None = None,
    jwks_timeout_seconds: float = 10.0,
) -> ApiSettings:
    db_url = database_url or URL.create(
        drivername="postgresql+psycopg",
        username="app",
        password="unused-in-auth-tests",
        host="127.0.0.1",
        port=55432,
        database="meal_planner_test",
    )
    return ApiSettings(
        database=DatabaseSettings(url=db_url),
        auth_url=auth_url,
        jwks_timeout_seconds=jwks_timeout_seconds,
    )


def test_me_returns_user_for_valid_es256_token(caplog: pytest.LogCaptureFixture) -> None:
    """AC-API-01, API-01, API-03, GEN-08: valid ES256 token returns user without logging token."""
    key = _SigningKey.generate("key-1")
    user_id = str(uuid.uuid4())
    email = "sam@example.com"
    token = key.sign(_valid_claims(sub=user_id, email=email))

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": user_id, "email": email}
    assert jwks.paths == ["/.well-known/jwks.json"]
    assert token not in caplog.text


def test_me_accepts_audience_as_list() -> None:
    """AC-API-01, API-01: valid ES256 token with aud as list containing expected audience works."""
    key = _SigningKey.generate("key-1")
    user_id = str(uuid.uuid4())
    token = key.sign(_valid_claims(sub=user_id, email="list@example.com", aud=["authenticated"]))

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"id": user_id, "email": "list@example.com"}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Basic abcdef"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer   "},
        {"Authorization": "Bearer token-one token-two"},
        {"Authorization": "Token abcdef"},
    ],
)
def test_me_rejects_missing_or_malformed_authorization_header(headers: dict[str, str]) -> None:
    """AC-API-02, API-01: missing or malformed Authorization header returns 401."""
    key = _SigningKey.generate("key-1")
    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            response = client.get("/api/me", headers=headers)

    _assert_not_authenticated(response)
    assert jwks.request_count == 0


def test_me_rejects_invalid_tokens() -> None:
    """AC-API-02, API-01: expired, unsigned, HS256, wrong key/iss/aud/exp/sub/kid/email -> 401."""
    trusted_key = _SigningKey.generate("key-1")
    other_same_kid = _SigningKey.generate("key-1")
    other_unknown_kid = _SigningKey.generate("key-unknown")
    now = int(time.time())

    cases: list[tuple[str, str]] = [
        ("not-a-jwt", "not-a-jwt"),
        ("malformed-three-parts", "a.b.c"),
        ("expired", trusted_key.sign(_valid_claims(exp=now - 60))),
        ("future-nbf", trusted_key.sign(_valid_claims(nbf=now + 300))),
        ("unsigned-none", _unsigned_jwt(_valid_claims(), kid=trusted_key.kid)),
        (
            "hs256-shared-secret",
            jwt.encode(
                _valid_claims(),
                "shared-secret-value-not-a-real-secret",
                algorithm="HS256",
                headers={"kid": trusted_key.kid},
            ),
        ),
        (
            "hs256-ec-public-pem",
            _hs256_jwt(_valid_claims(), trusted_key.public_pem(), kid=trusted_key.kid),
        ),
        ("other-key-same-kid", other_same_kid.sign(_valid_claims())),
        ("other-key-unknown-kid", other_unknown_kid.sign(_valid_claims())),
        ("wrong-iss", trusted_key.sign(_valid_claims(iss="wrong-issuer"))),
        (
            "missing-iss",
            trusted_key.sign({k: v for k, v in _valid_claims().items() if k != "iss"}),
        ),
        ("wrong-aud", trusted_key.sign(_valid_claims(aud="wrong-audience"))),
        (
            "missing-aud",
            trusted_key.sign({k: v for k, v in _valid_claims().items() if k != "aud"}),
        ),
        (
            "missing-exp",
            trusted_key.sign({k: v for k, v in _valid_claims().items() if k != "exp"}),
        ),
        ("bool-exp", trusted_key.sign(_valid_claims(exp=True))),
        ("sub-not-uuid", trusted_key.sign(_valid_claims(sub="not-a-uuid"))),
        ("sub-empty", trusted_key.sign(_valid_claims(sub=""))),
        ("sub-int", trusted_key.sign(_valid_claims(sub=12345))),
        ("sub-unhyphenated-hex", trusted_key.sign(_valid_claims(sub=uuid.uuid4().hex))),
        (
            "missing-sub",
            trusted_key.sign({k: v for k, v in _valid_claims().items() if k != "sub"}),
        ),
        ("missing-kid", trusted_key.sign(_valid_claims(), include_kid=False)),
        ("empty-kid", trusted_key.sign(_valid_claims(), headers={"kid": ""})),
        (
            "non-string-kid",
            _raw_es256_jwt(
                _valid_claims(),
                trusted_key.private_key,
                header={"alg": "ES256", "typ": "JWT", "kid": 123},
            ),
        ),
        (
            "missing-email",
            trusted_key.sign({k: v for k, v in _valid_claims().items() if k != "email"}),
        ),
        ("blank-email", trusted_key.sign(_valid_claims(email="   "))),
        ("non-string-email", trusted_key.sign(_valid_claims(email=42))),
    ]

    with _fake_jwks_server([trusted_key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            for label, token in cases:
                response = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
                assert response.status_code == 401, label
                _assert_not_authenticated(response)


def test_known_keys_stay_in_use_when_auth_stops_answering_and_recover() -> None:
    """AC-API-03, API-02: cached keys keep working when auth fails and refresh recovers later."""
    clock = _FakeClock()
    key = _SigningKey.generate("key-1")
    user_id = str(uuid.uuid4())
    token = key.sign(_valid_claims(sub=user_id, email="cached@example.com"))

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url), clock=clock)
        with TestClient(app) as client:
            # Cold fetch populates cache.
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code
                == 200
            )
            assert jwks.request_count == 1

            # Before TTL expires, cached key is reused with no fetch.
            clock.advance(JWKS_CACHE_TTL_SECONDS - 1)
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code
                == 200
            )
            assert jwks.request_count == 1

            # Auth stops answering and TTL expires -> refresh fails, known key stays in use.
            jwks.set_mode("error_500")
            clock.advance(2)
            resp = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
            assert resp.status_code == 200
            assert resp.json() == {"id": user_id, "email": "cached@example.com"}
            assert jwks.request_count == 2

            # Within 10s cooldown, no extra fetch occurs.
            clock.advance(JWKS_MIN_REFRESH_INTERVAL_SECONDS - 1)
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code
                == 200
            )
            assert jwks.request_count == 2

            # After cooldown and auth recovery, cache refreshes cleanly.
            jwks.set_mode("ok")
            clock.advance(2)
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code
                == 200
            )
            assert jwks.request_count == 3


@pytest.mark.parametrize("mode", ["empty", "invalid_json"])
def test_known_keys_survive_empty_or_invalid_jwks_refresh(mode: str) -> None:
    """AC-API-03, API-02: bad refresh keeps cached keys and unknown kid returns 401."""
    clock = _FakeClock()
    key = _SigningKey.generate("key-1")
    unknown_key = _SigningKey.generate("key-unknown")
    user_id = str(uuid.uuid4())
    valid_token = key.sign(_valid_claims(sub=user_id, email="keep@example.com"))
    unknown_token = unknown_key.sign(_valid_claims())

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url), clock=clock)
        with TestClient(app) as client:
            # Cold fetch caches key-1.
            resp = client.get("/api/me", headers={"Authorization": f"Bearer {valid_token}"})
            assert resp.status_code == 200
            assert jwks.request_count == 1

            # 10-minute refresh returns empty key list or invalid JSON; known key stays in use.
            jwks.set_mode(mode)
            clock.advance(JWKS_CACHE_TTL_SECONDS + 1)
            resp = client.get("/api/me", headers={"Authorization": f"Bearer {valid_token}"})
            assert resp.status_code == 200
            assert resp.json() == {"id": user_id, "email": "keep@example.com"}
            assert jwks.request_count == 2

            # Unknown kid gives 401 (not 503), within cooldown and after another failed fetch.
            _assert_not_authenticated(
                client.get("/api/me", headers={"Authorization": f"Bearer {unknown_token}"})
            )
            assert jwks.request_count == 2

            clock.advance(JWKS_MIN_REFRESH_INTERVAL_SECONDS + 1)
            _assert_not_authenticated(
                client.get("/api/me", headers={"Authorization": f"Bearer {unknown_token}"})
            )
            assert jwks.request_count == 3

            # Known key still works after the failed unknown-kid refresh.
            resp = client.get("/api/me", headers={"Authorization": f"Bearer {valid_token}"})
            assert resp.status_code == 200
            assert resp.json() == {"id": user_id, "email": "keep@example.com"}


@pytest.mark.parametrize("mode", ["error_500", "invalid_json", "empty", "stall"])
def test_no_known_keys_returns_503_when_jwks_fails(
    mode: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-API-03, API-02, GEN-04: no known keys + broken JWKS returns 503 without leaks."""
    key = _SigningKey.generate("key-1")
    token = key.sign(_valid_claims())

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        jwks.set_mode(mode)
        app = create_app(
            settings=_make_settings(jwks.url, jwks_timeout_seconds=0.3),
        )
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            start = time.monotonic()
            response = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
            elapsed = time.monotonic() - start

    _assert_service_unavailable(response)
    assert elapsed < 2.0
    for leaked in ("boom-secret-detail", "Traceback", token):
        assert leaked not in response.text
        assert leaked not in caplog.text


def test_no_known_keys_unreachable_auth_returns_503_but_bad_headers_return_401() -> None:
    """AC-API-03, API-01, API-02: unreachable auth yields 503 for ES256 token, 401 for bad auth."""
    closed_port = _get_closed_local_port()
    key = _SigningKey.generate("key-1")
    es256_token = key.sign(_valid_claims())
    unsigned_token = _unsigned_jwt(_valid_claims(), kid="key-1")
    hs256_token = jwt.encode(
        _valid_claims(),
        "shared-secret-value-not-a-real-secret",
        algorithm="HS256",
        headers={"kid": "k"},
    )

    app = create_app(
        settings=_make_settings(f"http://127.0.0.1:{closed_port}", jwks_timeout_seconds=0.5),
    )
    with TestClient(app) as client:
        _assert_not_authenticated(client.get("/api/me"))
        _assert_not_authenticated(
            client.get("/api/me", headers={"Authorization": f"Bearer {unsigned_token}"})
        )
        _assert_not_authenticated(
            client.get("/api/me", headers={"Authorization": f"Bearer {hs256_token}"})
        )
        _assert_service_unavailable(
            client.get("/api/me", headers={"Authorization": f"Bearer {es256_token}"})
        )


def test_unknown_kid_refreshes_at_most_once_per_10_seconds_and_picks_up_rotation() -> None:
    """AC-API-03, API-02: unknown kids cause <=1 fetch in 10s, then accept rotated key."""
    clock = _FakeClock()
    key1 = _SigningKey.generate("key-1")
    key2 = _SigningKey.generate("key-2")
    token1 = key1.sign(_valid_claims(email="one@example.com"))
    token2 = key2.sign(_valid_claims(email="two@example.com"))

    with _fake_jwks_server([key1.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url), clock=clock)
        with TestClient(app) as client:
            # Initial fetch populates key-1.
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token1}"}).status_code
                == 200
            )
            assert jwks.request_count == 1

            # Advance past cooldown so the first unknown kid is allowed to trigger a fetch.
            clock.advance(JWKS_MIN_REFRESH_INTERVAL_SECONDS + 1)
            jwks.reset_count()

            # Fire concurrent requests with unknown kids.
            worker_count = 6
            barrier = threading.Barrier(worker_count)

            def _call_unknown(idx: int) -> int:
                unknown = _SigningKey.generate(f"unknown-{idx}")
                tok = unknown.sign(_valid_claims())
                barrier.wait(timeout=2.0)
                return client.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).status_code

            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                statuses = list(pool.map(_call_unknown, range(worker_count)))

            assert statuses == [401] * worker_count
            assert jwks.request_count == 1

            # Sequential unknown kid within 10s does not refetch.
            clock.advance(JWKS_MIN_REFRESH_INTERVAL_SECONDS - 1)
            _assert_not_authenticated(
                client.get("/api/me", headers={"Authorization": f"Bearer {token2}"})
            )
            assert jwks.request_count == 1

            # Auth rotates keys; after 10s cooldown elapses, rotated key-2 is fetched and accepted.
            jwks.set_keys([key2.public_jwk()])
            clock.advance(2)
            resp = client.get("/api/me", headers={"Authorization": f"Bearer {token2}"})
            assert resp.status_code == 200
            assert resp.json()["email"] == "two@example.com"
            assert jwks.request_count == 2


def test_non_es256_and_invalid_jwks_entries_are_ignored() -> None:
    """API-01, API-02: only valid public ES256 P-256 verify keys are loaded from JWKS."""
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_jwk = json.loads(RSAAlgorithm.to_jwk(rsa_priv.public_key()))
    rsa_jwk.update({"kid": "rsa-1", "alg": "RS256", "use": "sig"})

    p384_priv = ec.generate_private_key(ec.SECP384R1())
    p384_jwk = json.loads(ECAlgorithm.to_jwk(p384_priv.public_key()))
    p384_jwk.update({"kid": "p384-1", "alg": "ES384", "use": "sig"})

    bad_key_ops = _SigningKey.generate("bad-ops").public_jwk(key_ops=["encrypt"])
    bad_use = _SigningKey.generate("bad-use").public_jwk(use="enc")
    private_jwk = json.loads(ECAlgorithm.to_jwk(_SigningKey.generate("has-d").private_key))
    private_jwk.update({"kid": "has-d", "alg": "ES256", "use": "sig", "key_ops": ["verify"]})

    good_key = _SigningKey.generate("good-1")
    token = good_key.sign(_valid_claims())

    # Only invalid keys -> 503 because no usable ES256 key exists.
    with _fake_jwks_server([rsa_jwk, p384_jwk, bad_key_ops, bad_use, private_jwk]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            _assert_service_unavailable(
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
            )

    # Mixed invalid + valid key -> valid key works, invalid kids rejected with 401.
    with _fake_jwks_server([rsa_jwk, p384_jwk, bad_key_ops, good_key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url))
        with TestClient(app) as client:
            assert (
                client.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code
                == 200
            )
            for rejected_kid in ("rsa-1", "p384-1", "bad-ops"):
                spoof = _SigningKey.generate(rejected_kid).sign(_valid_claims())
                _assert_not_authenticated(
                    client.get("/api/me", headers={"Authorization": f"Bearer {spoof}"})
                )


def test_every_core_api_route_outside_public_list_requires_token(
    test_database_url: URL,
) -> None:
    """AC-API-04, API-04: every route outside PUBLIC_API_ENDPOINTS returns 401 without a token."""
    key = _SigningKey.generate("key-1")
    token = key.sign(_valid_claims())

    with _fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, database_url=test_database_url))

        expected_public = {
            ("GET", "/api/health"),
            ("GET", "/api/config"),
            ("GET", "/api/docs"),
            ("GET", "/api/openapi.json"),
        }
        assert expected_public == PUBLIC_API_ENDPOINTS

        route_methods: list[tuple[str, str]] = []
        for ctx in iter_route_contexts(app.routes):
            path = ctx.path
            assert isinstance(path, str)
            methods = getattr(ctx.route, "methods", None) or set()
            for method in sorted(methods):
                if method == "HEAD":
                    continue
                route_methods.append((str(method), path))

        assert ("GET", "/api/me") in route_methods
        with TestClient(app) as client:
            for method, path in route_methods:
                response = client.request(method, path)
                if (method, path) in PUBLIC_API_ENDPOINTS:
                    assert response.status_code == 200, (method, path, response.status_code)
                else:
                    assert response.status_code == 401, (method, path, response.status_code)
                    _assert_not_authenticated(response)

            # Default-deny: an ad-hoc route without an explicit auth dependency is protected.
            @app.get("/api/__unlisted-protected")
            def unlisted() -> dict[str, bool]:
                return {"ok": True}

            prefixed = APIRouter()

            @prefixed.get("/__prefixed-protected")
            def prefixed_protected() -> dict[str, bool]:
                return {"ok": True}

            app.include_router(prefixed, prefix="/api")

            for protected_path in ("/api/__unlisted-protected", "/api/__prefixed-protected"):
                _assert_not_authenticated(client.get(protected_path))
                ok = client.get(protected_path, headers={"Authorization": f"Bearer {token}"})
                assert ok.status_code == 200, protected_path
                assert ok.json() == {"ok": True}
