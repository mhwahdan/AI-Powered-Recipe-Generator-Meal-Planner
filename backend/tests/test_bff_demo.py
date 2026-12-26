import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
import redis
from fastapi.testclient import TestClient

from app.api.auth import AccessTokenVerifier, JwksKeyStore, extract_bearer_token
from app.bff import auth as bff_auth
from app.bff.clients import AuthClient
from app.bff.main import create_app as create_bff_app
from app.bff.sessions import (
    SESSION_KEY_PREFIX,
    SESSION_TTL_SECONDS,
    SessionData,
    session_key,
    session_lock_key,
)
from app.bff.settings import BffSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests import BFF_ENV_VARS
from tests.helpers import get_closed_local_port

BACKEND_DIR = Path(__file__).resolve().parents[1]

DEMO_EMAIL = "demo@example.com"
TEST_DEMO_PASSWORD = "LocalTestDemoPassword123!"


class _FakeAuthServer:
    """Minimal stand-in for Supabase Auth used only to simulate failure/collision sequences."""

    def __init__(self, responses: list[tuple[int, bytes, str]] | None = None) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._responses: list[tuple[int, bytes, str]] = list(responses or [])
        self._stall = False
        self._requests: list[tuple[str, str, dict[str, Any] | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                parsed_body: dict[str, Any] | None = None
                if raw_body:
                    try:
                        candidate = json.loads(raw_body)
                        if isinstance(candidate, dict):
                            parsed_body = candidate
                    except ValueError:
                        parsed_body = None
                with outer._lock:
                    outer._requests.append((self.command, self.path, parsed_body))
                    stall = outer._stall
                    if outer._responses:
                        status, body, content_type = outer._responses.pop(0)
                    else:
                        status, body, content_type = (
                            500,
                            b'{"error_code":"unexpected_failure","msg":"default"}',
                            "application/json",
                        )
                if stall:
                    outer._stop_event.wait(timeout=10.0)
                    return
                self.send_response(status)
                if status != 204:
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if status != 204 and body:
                    self.wfile.write(body)

            def do_POST(self) -> None:
                self._handle()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, dict[str, Any] | None]]:
        with self._lock:
            return list(self._requests)

    def set_stall(self, stall: bool) -> None:
        with self._lock:
            self._stall = stall

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class _AuthProxy:
    """HTTP proxy to real Supabase Auth that records request method/path pairs."""

    def __init__(self, target_url: str) -> None:
        self._target_url = target_url.rstrip("/")
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                with outer._lock:
                    outer._requests.append((self.command, self.path))
                fwd_headers: dict[str, str] = {}
                for name in ("Authorization", "Content-Type"):
                    val = self.headers.get(name)
                    if val is not None:
                        fwd_headers[name] = val
                with httpx2.Client(timeout=10.0, trust_env=False) as client:
                    resp = client.request(
                        self.command,
                        f"{outer._target_url}{self.path}",
                        content=raw_body or None,
                        headers=fwd_headers,
                    )
                self.send_response(resp.status_code)
                if resp.status_code != 204:
                    self.send_header(
                        "Content-Type",
                        resp.headers.get("content-type", "application/json"),
                    )
                    self.send_header("Content-Length", str(len(resp.content)))
                self.end_headers()
                if resp.status_code != 204 and resp.content:
                    self.wfile.write(resp.content)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str]]:
        with self._lock:
            return list(self._requests)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class _StubCoreApi:
    """Minimal HTTP core API stub exposing /api/config and JWT-verified /api/me."""

    def __init__(self, *, auth_url: str) -> None:
        self._jwks = JwksKeyStore(
            f"{auth_url.rstrip('/')}/.well-known/jwks.json",
            timeout_seconds=3.0,
        )
        self._verifier = AccessTokenVerifier(self._jwks)
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/api/config":
                    self._send(200, json.dumps({"sample_mode": True}).encode("utf-8"))
                    return
                if self.path == "/api/me":
                    try:
                        token = extract_bearer_token(self.headers.get("Authorization"))
                        user = outer._verifier.verify(token)
                    except Exception:
                        self._send(
                            401,
                            json.dumps(
                                {
                                    "code": "not_authenticated",
                                    "message": "Authentication required.",
                                    "fields": [],
                                }
                            ).encode("utf-8"),
                        )
                        return
                    self._send(200, user.model_dump_json().encode("utf-8"))
                    return
                self._send(
                    404,
                    json.dumps({"code": "not_found", "message": "Not found.", "fields": []}).encode(
                        "utf-8"
                    ),
                )

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
        self._jwks.close()


@contextmanager
def _fake_auth_server(
    responses: list[tuple[int, bytes, str]] | None = None,
) -> Iterator[_FakeAuthServer]:
    server = _FakeAuthServer(responses)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@contextmanager
def _auth_proxy(target_url: str) -> Iterator[_AuthProxy]:
    proxy = _AuthProxy(target_url)
    proxy.start()
    try:
        yield proxy
    finally:
        proxy.stop()


@contextmanager
def _core_api_stub(*, auth_url: str) -> Iterator[_StubCoreApi]:
    stub = _StubCoreApi(auth_url=auth_url)
    stub.start()
    try:
        yield stub
    finally:
        stub.stop()


def _json_resp(status: int, payload: Any) -> tuple[int, bytes, str]:
    return (status, json.dumps(payload).encode("utf-8"), "application/json")


def _valid_auth_resp(
    *,
    user_id: str | None = None,
    email: str = DEMO_EMAIL,
    access_token: str = "fake-demo-access-token",
    refresh_token: str = "fake-demo-refresh-token",
    expires_in: int = 600,
) -> tuple[int, bytes, str]:
    return _json_resp(
        200,
        {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": expires_in,
            "user": {"id": user_id or str(uuid.uuid4()), "email": email},
        },
    )


def _unique_email(prefix: str = "demo-test") -> str:
    return f"{prefix}-{uuid.uuid4().hex}@example.com"


def _make_settings(
    *,
    redis_url: str,
    auth_url: str,
    api_url: str = "http://127.0.0.1:8000",
    cookie_secure: bool = False,
    demo_account_enabled: bool = True,
    demo_password: str = TEST_DEMO_PASSWORD,
    auth_timeout_seconds: float = 10.0,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        cookie_secure=cookie_secure,
        demo_account_enabled=demo_account_enabled,
        demo_password=demo_password,
        auth_timeout_seconds=auth_timeout_seconds,
    )


def _parse_set_cookie(header: str) -> tuple[str, str, dict[str, str | bool]]:
    parts = [part.strip() for part in header.split(";")]
    assert parts and "=" in parts[0], f"Malformed Set-Cookie header: {header!r}"
    name, value = parts[0].split("=", 1)
    attrs: dict[str, str | bool] = {}
    for attr in parts[1:]:
        if "=" in attr:
            k, v = attr.split("=", 1)
            attrs[k.strip().lower()] = v.strip()
        else:
            attrs[attr.strip().lower()] = True
    return name, value, attrs


def _assert_session_cookie(response: Any, *, secure: bool) -> str:
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1, f"Expected 1 Set-Cookie header, got {headers!r}"
    name, token, attrs = _parse_set_cookie(headers[0])
    assert name == "session"
    assert len(token) >= 43
    assert attrs.get("httponly") is True
    same_site = attrs.get("samesite")
    assert isinstance(same_site, str) and same_site.lower() == "lax"
    assert attrs.get("path") == "/bff"
    assert attrs.get("max-age") == str(SESSION_TTL_SECONDS)
    if secure:
        assert attrs.get("secure") is True
    else:
        assert "secure" not in attrs
    return token


def _assert_error(
    response: Any,
    *,
    status: int,
    code: str,
) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    if code == "service_unavailable":
        assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
    else:
        assert isinstance(body["message"], str) and body["message"].strip() != ""
    assert body["fields"] == []
    return body


@pytest.fixture()
def redis_cleanup(test_redis_url: str) -> Iterator[tuple[redis.Redis, list[str]]]:
    client: redis.Redis = redis.Redis.from_url(
        test_redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        retry_on_timeout=False,
    )
    tokens: list[str] = []
    try:
        yield client, tokens
    finally:
        keys: list[str] = []
        for token in tokens:
            if token:
                keys.append(session_key(token))
                keys.append(session_lock_key(token))
        if keys:
            client.delete(*keys)
        client.close()


# ---------------------------------------------------------------------------
# AC-BFF-13: concurrent demo sign-in against real Redis + real Supabase Auth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_ac_bff_13_concurrent_demo_requests_across_two_bff_copies(
    cookie_secure: bool,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-13, BFF-05, BFF-06, BFF-07, BFF-13, GEN-08, GEN-12."""
    raw_redis, tokens = redis_cleanup
    barrier = threading.Barrier(2)

    with _core_api_stub(auth_url=test_auth_url) as core_api:
        settings = _make_settings(
            redis_url=test_redis_url,
            api_url=core_api.url,
            auth_url=test_auth_url,
            cookie_secure=cookie_secure,
        )
        app1 = create_bff_app(settings=settings)
        app2 = create_bff_app(settings=settings)

        with (
            caplog.at_level("DEBUG"),
            TestClient(app1) as client1,
            TestClient(app2) as client2,
        ):

            def _call(client: TestClient) -> Any:
                barrier.wait(timeout=5.0)
                return client.post("/bff/auth/demo")

            with ThreadPoolExecutor(max_workers=2) as pool:
                res1, res2 = list(pool.map(_call, (client1, client2)))

            assert res1.status_code == 200, res1.text
            assert res2.status_code == 200, res2.text
            body1 = res1.json()
            body2 = res2.json()
            assert set(body1.keys()) == {"id", "email"}
            assert body1["email"] == DEMO_EMAIL
            assert body1 == body2
            assert str(uuid.UUID(body1["id"])) == body1["id"].lower()

            token1 = _assert_session_cookie(res1, secure=cookie_secure)
            token2 = _assert_session_cookie(res2, secure=cookie_secure)
            tokens.extend([token1, token2])
            assert token1 != token2

            for token, res in ((token1, res1), (token2, res2)):
                key = f"{SESSION_KEY_PREFIX}{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
                assert raw_redis.exists(key) == 1
                assert raw_redis.exists(token) == 0
                raw_entry = raw_redis.get(key)
                assert isinstance(raw_entry, str)
                session = SessionData.from_json(raw_entry)
                for secret in (
                    TEST_DEMO_PASSWORD,
                    token,
                    session.access_token,
                    session.refresh_token,
                ):
                    assert secret not in res.text
                    assert secret not in caplog.text

            # Both sessions work across both BFF instances via /bff/bootstrap.
            boot1 = client2.get("/bff/bootstrap", headers={"Cookie": f"session={token1}"})
            boot2 = client1.get("/bff/bootstrap", headers={"Cookie": f"session={token2}"})
            assert boot1.status_code == 200 and boot1.json()["user"] == body1
            assert boot2.status_code == 200 and boot2.json()["user"] == body2


def test_ac_bff_13_guaranteed_first_creation_race_on_real_auth(
    monkeypatch: pytest.MonkeyPatch,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-13, BFF-13: two simultaneous first demo sign-ins both succeed on real auth."""
    _raw_redis, tokens = redis_cleanup
    fresh_demo_email = _unique_email("demo-race")
    monkeypatch.setattr(bff_auth, "DEMO_EMAIL", fresh_demo_email)
    barrier = threading.Barrier(2)

    with _auth_proxy(test_auth_url) as proxy:
        settings = _make_settings(redis_url=test_redis_url, auth_url=proxy.url)
        app1 = create_bff_app(settings=settings)
        app2 = create_bff_app(settings=settings)

        with TestClient(app1) as client1, TestClient(app2) as client2:

            def _call(client: TestClient) -> Any:
                barrier.wait(timeout=5.0)
                return client.post("/bff/auth/demo")

            with ThreadPoolExecutor(max_workers=2) as pool:
                res1, res2 = list(pool.map(_call, (client1, client2)))

    assert res1.status_code == 200, res1.text
    assert res2.status_code == 200, res2.text
    assert res1.json()["email"] == fresh_demo_email
    assert res1.json() == res2.json()
    tokens.append(_assert_session_cookie(res1, secure=False))
    tokens.append(_assert_session_cookie(res2, secure=False))

    paths = [path for _method, path in proxy.requests]
    assert "/token?grant_type=password" in paths
    assert "/signup" in paths


# ---------------------------------------------------------------------------
# AC-BFF-13: simulated signup collisions and failure paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("auth_responses", "expected_calls"),
    [
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "race"}),
                _json_resp(422, {"error_code": "user_already_exists", "msg": "dup"}),
                _valid_auth_resp(),
            ],
            4,
        ),
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "race"}),
                _valid_auth_resp(),
            ],
            3,
        ),
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(422, {"error_code": "user_already_exists", "msg": "dup"}),
                _valid_auth_resp(),
            ],
            3,
        ),
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(422, {"error_code": "email_exists", "msg": "dup"}),
                _valid_auth_resp(),
            ],
            3,
        ),
    ],
)
def test_demo_signup_collision_sequences_succeed_with_fixed_attempts(
    auth_responses: list[tuple[int, bytes, str]],
    expected_calls: int,
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-13: handles 500 and already-exists collisions without looping."""
    _raw_redis, tokens = redis_cleanup
    with _fake_auth_server(auth_responses) as auth:
        app = create_bff_app(settings=_make_settings(redis_url=test_redis_url, auth_url=auth.url))
        with TestClient(app) as client:
            res = client.post("/bff/auth/demo")

    assert res.status_code == 200, res.text
    assert res.json()["email"] == DEMO_EMAIL
    tokens.append(_assert_session_cookie(res, secure=False))
    assert len(auth.requests) == expected_calls


@pytest.mark.parametrize(
    ("auth_responses", "expected_calls"),
    [
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "fail1"}),
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "fail2"}),
                _valid_auth_resp(),
            ],
            3,
        ),
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(502, {"error_code": "bad_gateway", "msg": "down"}),
                _valid_auth_resp(),
            ],
            2,
        ),
        (
            [
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "down"}),
                _valid_auth_resp(),
            ],
            1,
        ),
        (
            [
                _json_resp(400, {"error_code": "invalid_credentials", "msg": "bad"}),
                _json_resp(422, {"error_code": "user_already_exists", "msg": "dup"}),
                _json_resp(500, {"error_code": "unexpected_failure", "msg": "retry-down"}),
            ],
            3,
        ),
    ],
)
def test_demo_auth_5xx_returns_503_without_looping(
    auth_responses: list[tuple[int, bytes, str]],
    expected_calls: int,
    test_redis_url: str,
) -> None:
    """BFF-13: 5xx responses return 503 with fixed attempts and no loop."""
    with _fake_auth_server(auth_responses) as auth:
        app = create_bff_app(settings=_make_settings(redis_url=test_redis_url, auth_url=auth.url))
        with TestClient(app) as client:
            res = client.post("/bff/auth/demo")

    _assert_error(res, status=503, code="service_unavailable")
    assert res.headers.get_list("set-cookie") == []
    assert len(auth.requests) == expected_calls


def test_demo_unreachable_and_timeout_auth_return_503(test_redis_url: str) -> None:
    """BFF-13, GEN-13: unreachable or timing-out auth returns 503."""
    closed_port = get_closed_local_port()
    down_app = create_bff_app(
        settings=_make_settings(
            redis_url=test_redis_url,
            auth_url=f"http://127.0.0.1:{closed_port}",
            auth_timeout_seconds=0.25,
        )
    )
    with TestClient(down_app) as client:
        start = time.monotonic()
        res = client.post("/bff/auth/demo")
        assert time.monotonic() - start < 1.0
    _assert_error(res, status=503, code="service_unavailable")

    with _fake_auth_server() as auth:
        auth.set_stall(True)
        stall_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                auth_url=auth.url,
                auth_timeout_seconds=0.25,
            )
        )
        with TestClient(stall_app) as client:
            start = time.monotonic()
            res = client.post("/bff/auth/demo")
            assert time.monotonic() - start < 1.0
    _assert_error(res, status=503, code="service_unavailable")


@pytest.mark.parametrize(
    ("auth_responses", "expected_code_in_log"),
    [
        (
            [_json_resp(400, {"error_code": "mystery_error", "msg": "secret-upstream-msg"})],
            "mystery_error",
        ),
        (
            [
                _json_resp(
                    400,
                    {"error_code": "invalid_credentials", "msg": "secret-upstream-msg"},
                ),
                _json_resp(422, {"error_code": "weak_password", "msg": "secret-upstream-msg"}),
            ],
            "weak_password",
        ),
    ],
)
def test_demo_unexpected_auth_4xx_returns_500_without_leaks(
    auth_responses: list[tuple[int, bytes, str]],
    expected_code_in_log: str,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BFF-13, GEN-08: unexpected 4xx returns 500, logs error_code, never leaks message/password."""
    with _fake_auth_server(auth_responses) as auth:
        app = create_bff_app(settings=_make_settings(redis_url=test_redis_url, auth_url=auth.url))
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            res = client.post("/bff/auth/demo")

    _assert_error(res, status=500, code="internal_error")
    assert res.headers.get_list("set-cookie") == []
    assert expected_code_in_log in caplog.text
    for secret in ("secret-upstream-msg", TEST_DEMO_PASSWORD):
        assert secret not in res.text
        assert secret not in caplog.text


# ---------------------------------------------------------------------------
# BFF-13: wrong DEMO_PASSWORD, disabled, and missing/unusable DEMO_PASSWORD
# ---------------------------------------------------------------------------


def test_demo_wrong_password_returns_500_and_logs_reason_without_password(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BFF-13, GEN-08: existing demo account with different password returns 500."""
    _raw_redis, tokens = redis_cleanup
    wrong_password = "DifferentDemoPassword456!"

    # Ensure demo@example.com exists with TEST_DEMO_PASSWORD.
    setup_app = create_bff_app(
        settings=_make_settings(redis_url=test_redis_url, auth_url=test_auth_url)
    )
    with TestClient(setup_app) as client:
        ok = client.post("/bff/auth/demo")
        assert ok.status_code == 200, ok.text
        tokens.append(_assert_session_cookie(ok, secure=False))

    wrong_app = create_bff_app(
        settings=_make_settings(
            redis_url=test_redis_url,
            auth_url=test_auth_url,
            demo_password=wrong_password,
        )
    )
    with caplog.at_level("DEBUG"), TestClient(wrong_app) as client:
        res = client.post("/bff/auth/demo")

    _assert_error(res, status=500, code="internal_error")
    assert res.headers.get_list("set-cookie") == []
    assert "different password" in caplog.text.lower()
    for secret in (TEST_DEMO_PASSWORD, wrong_password):
        assert secret not in res.text
        assert secret not in caplog.text


def test_ac_bff_13_demo_disabled_returns_404_without_calling_auth(
    test_redis_url: str,
) -> None:
    """AC-BFF-13, BFF-13: demo off returns 404 demo_disabled and does not call auth."""
    with _fake_auth_server() as auth:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                auth_url=auth.url,
                demo_account_enabled=False,
            )
        )
        with TestClient(app) as client:
            res = client.post("/bff/auth/demo")

    _assert_error(res, status=404, code="demo_disabled")
    assert res.headers.get_list("set-cookie") == []
    assert auth.requests == []


@pytest.mark.parametrize(
    "bad_password",
    [
        "",
        "        ",
        "1234567",
        "a" * 73,
        "é" * 40,
    ],
)
def test_demo_missing_or_unusable_password_returns_500_without_calling_auth(
    bad_password: str,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BFF-13, GEN-08: unusable DEMO_PASSWORD fails fast with 500 and logs reason safely."""
    with _fake_auth_server() as auth:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                auth_url=auth.url,
                demo_account_enabled=True,
                demo_password=bad_password,
            )
        )
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            res = client.post("/bff/auth/demo")

    _assert_error(res, status=500, code="internal_error")
    assert res.headers.get_list("set-cookie") == []
    assert auth.requests == []
    assert "DEMO_PASSWORD" in caplog.text
    if bad_password.strip():
        assert bad_password not in res.text
        assert bad_password not in caplog.text


# ---------------------------------------------------------------------------
# BFF-09: demo sign-in replaces an existing session
# ---------------------------------------------------------------------------


def test_demo_sign_in_replaces_existing_session(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-09, BFF-13: demo sign-in deletes old session and revokes its refresh token."""
    raw_redis, tokens = redis_cleanup
    app = create_bff_app(settings=_make_settings(redis_url=test_redis_url, auth_url=test_auth_url))

    with TestClient(app) as client:
        reg = client.post(
            "/bff/auth/register",
            json={"email": _unique_email("replace-before-demo"), "password": "ValidPassword123!"},
        )
        assert reg.status_code == 201, reg.text
        old_token = _assert_session_cookie(reg, secure=False)
        tokens.append(old_token)
        old_raw = raw_redis.get(session_key(old_token))
        assert isinstance(old_raw, str)
        old_session = SessionData.from_json(old_raw)

        demo = client.post("/bff/auth/demo", headers={"Cookie": f"session={old_token}"})
        assert demo.status_code == 200, demo.text
        assert demo.json()["email"] == DEMO_EMAIL
        new_token = _assert_session_cookie(demo, secure=False)
        tokens.append(new_token)

    assert new_token != old_token
    assert raw_redis.exists(session_key(old_token)) == 0
    assert raw_redis.exists(session_key(new_token)) == 1
    with AuthClient(test_auth_url) as auth_client:
        refresh = auth_client.post(
            "/token",
            params={"grant_type": "refresh_token"},
            json={"refresh_token": old_session.refresh_token},
        )
    assert 400 <= refresh.status_code < 500


# ---------------------------------------------------------------------------
# BFF-11: Origin check covers POST /bff/auth/demo
# ---------------------------------------------------------------------------


def test_demo_endpoint_enforces_origin_check(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: Origin mismatch blocks demo sign-in without calling auth."""
    _raw_redis, tokens = redis_cleanup
    with _fake_auth_server() as auth:
        fake_app = create_bff_app(
            settings=_make_settings(redis_url=test_redis_url, auth_url=auth.url)
        )
        with TestClient(fake_app, base_url="http://app.example:8080") as client:
            blocked = client.post(
                "/bff/auth/demo",
                headers={"Origin": "http://evil.example"},
            )
            _assert_error(blocked, status=403, code="origin_mismatch")
            assert blocked.headers.get_list("set-cookie") == []
    assert auth.requests == []

    real_app = create_bff_app(
        settings=_make_settings(redis_url=test_redis_url, auth_url=test_auth_url)
    )
    with TestClient(real_app, base_url="http://app.example:8080") as client:
        matching = client.post(
            "/bff/auth/demo",
            headers={"Origin": "http://app.example:8080"},
        )
        assert matching.status_code == 200, matching.text
        tokens.append(_assert_session_cookie(matching, secure=False))

        missing = client.post("/bff/auth/demo")
        assert missing.status_code == 200, missing.text
        tokens.append(_assert_session_cookie(missing, secure=False))


# ---------------------------------------------------------------------------
# AC-BFF-14: demo email is refused on normal register and login
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("demo_enabled", [True, False])
@pytest.mark.parametrize("email_input", [DEMO_EMAIL, "  Demo@Example.com  "])
def test_ac_bff_14_normal_register_and_login_refuse_demo_email(
    demo_enabled: bool,
    email_input: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-14, BFF-13: register returns 409 and login returns 401 without calling auth."""
    _raw_redis, tokens = redis_cleanup

    # Compare login response against a real wrong-password response on Supabase Auth.
    real_app = create_bff_app(
        settings=_make_settings(
            redis_url=test_redis_url,
            auth_url=test_auth_url,
            demo_account_enabled=demo_enabled,
        )
    )
    with TestClient(real_app) as client:
        regular_email = _unique_email("regular")
        reg = client.post(
            "/bff/auth/register",
            json={"email": regular_email, "password": "RightPassword123!"},
        )
        assert reg.status_code == 201, reg.text
        tokens.append(_assert_session_cookie(reg, secure=False))
        wrong_pw = client.post(
            "/bff/auth/login",
            json={"email": regular_email, "password": "WrongPassword123!"},
        )
    _assert_error(wrong_pw, status=401, code="invalid_credentials")

    with _fake_auth_server() as auth:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                auth_url=auth.url,
                demo_account_enabled=demo_enabled,
            )
        )
        with TestClient(app) as client:
            reg_demo = client.post(
                "/bff/auth/register",
                json={"email": email_input, "password": TEST_DEMO_PASSWORD},
            )
            login_demo = client.post(
                "/bff/auth/login",
                json={"email": email_input, "password": TEST_DEMO_PASSWORD},
            )

    _assert_error(reg_demo, status=409, code="email_taken")
    assert reg_demo.headers.get_list("set-cookie") == []
    _assert_error(login_demo, status=401, code="invalid_credentials")
    assert login_demo.headers.get_list("set-cookie") == []
    assert login_demo.json() == wrong_pw.json()
    assert auth.requests == []


# ---------------------------------------------------------------------------
# BFF-14: python -m app.bff.demo_token
# ---------------------------------------------------------------------------


def _run_demo_token_cli(overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in BFF_ENV_VARS}
    env["GEMINI_API_KEY"] = ""
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-m", "app.bff.demo_token"],
        cwd=BACKEND_DIR,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def test_bff_14_demo_token_prints_valid_token_without_touching_redis(
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """BFF-14, GEN-08: prints only an access token accepted by /api/me and creates no session."""
    raw_redis: redis.Redis = redis.Redis.from_url(
        test_redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        retry_on_timeout=False,
    )
    try:
        keys_before = sorted(raw_redis.keys("session:*"))
        result = _run_demo_token_cli(
            {
                "AUTH_URL": test_auth_url,
                "REDIS_URL": test_redis_url,
                "DEMO_ACCOUNT_ENABLED": "true",
                "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
            }
        )
        keys_after = sorted(raw_redis.keys("session:*"))
    finally:
        raw_redis.close()

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    token = lines[0]
    assert token and token == token.strip()
    assert len(token.split(".")) == 3
    assert TEST_DEMO_PASSWORD not in result.stdout
    assert keys_after == keys_before

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        httpx2.Client(timeout=5.0, trust_env=False) as client,
    ):
        me = client.get(
            f"{core_api.url}/api/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert me.status_code == 200, me.text
    assert me.json()["email"] == DEMO_EMAIL

    # Works even when Redis is unreachable (proves the CLI never touches Redis).
    closed_port = get_closed_local_port()
    no_redis = _run_demo_token_cli(
        {
            "AUTH_URL": test_auth_url,
            "REDIS_URL": f"redis://127.0.0.1:{closed_port}/0",
            "DEMO_ACCOUNT_ENABLED": "true",
            "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
        }
    )
    assert no_redis.returncode == 0, no_redis.stderr
    assert no_redis.stderr == ""
    assert len(no_redis.stdout.splitlines()) == 1
    assert len(no_redis.stdout.strip().split(".")) == 3


def test_bff_14_demo_token_disabled_does_not_call_auth() -> None:
    """BFF-14: disabled demo exits non-zero with one-line stderr and no auth call."""
    with _fake_auth_server() as auth:
        result = _run_demo_token_cli(
            {
                "AUTH_URL": auth.url,
                "DEMO_ACCOUNT_ENABLED": "false",
                "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
            }
        )
    assert result.returncode != 0
    assert result.stdout == ""
    err_lines = result.stderr.splitlines()
    assert len(err_lines) == 1 and err_lines[0].startswith("Demo token failed:")
    assert TEST_DEMO_PASSWORD not in result.stderr
    assert auth.requests == []


@pytest.mark.parametrize("bad_password", ["", "shortpw"])
def test_bff_14_demo_token_missing_or_short_password_errors_safely(bad_password: str) -> None:
    """BFF-14, GEN-08: missing or short DEMO_PASSWORD fails without calling auth or leaking."""
    with _fake_auth_server() as auth:
        result = _run_demo_token_cli(
            {
                "AUTH_URL": auth.url,
                "DEMO_ACCOUNT_ENABLED": "true",
                "DEMO_PASSWORD": bad_password,
            }
        )
    assert result.returncode != 0
    assert result.stdout == ""
    err_lines = result.stderr.splitlines()
    assert len(err_lines) == 1 and err_lines[0].startswith("Demo token failed:")
    if bad_password:
        assert bad_password not in result.stderr
    assert auth.requests == []


def test_bff_14_demo_token_wrong_password_and_auth_errors(
    test_auth_url: str,
) -> None:
    """BFF-14, GEN-08: wrong password, unreachable auth, and invalid URL emit one-line stderr."""
    # Ensure demo@example.com exists with TEST_DEMO_PASSWORD.
    setup = _run_demo_token_cli(
        {
            "AUTH_URL": test_auth_url,
            "DEMO_ACCOUNT_ENABLED": "true",
            "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
        }
    )
    assert setup.returncode == 0, setup.stderr

    wrong_password = "DifferentDemoPassword456!"
    cases = [
        {
            "AUTH_URL": test_auth_url,
            "DEMO_ACCOUNT_ENABLED": "true",
            "DEMO_PASSWORD": wrong_password,
        },
        {
            "AUTH_URL": f"http://127.0.0.1:{get_closed_local_port()}",
            "DEMO_ACCOUNT_ENABLED": "true",
            "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
        },
        {
            "AUTH_URL": "not-a-url",
            "DEMO_ACCOUNT_ENABLED": "true",
            "DEMO_PASSWORD": TEST_DEMO_PASSWORD,
        },
    ]
    for env_overrides in cases:
        result = _run_demo_token_cli(env_overrides)
        assert result.returncode != 0
        assert result.stdout == ""
        err_lines = result.stderr.splitlines()
        assert len(err_lines) == 1 and err_lines[0].startswith("Demo token failed:")
        assert TEST_DEMO_PASSWORD not in result.stderr
        assert wrong_password not in result.stderr
