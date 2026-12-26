import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Annotated, Any

import httpx2
import pytest
import redis
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.bff import auth as bff_auth
from app.bff.access import require_user_core_api
from app.bff.clients import AuthClient
from app.bff.main import create_app as create_bff_app
from app.bff.renewal import UserCoreApi
from app.bff.sessions import (
    SESSION_TTL_SECONDS,
    SessionData,
    SessionStoreError,
    session_key,
    session_lock_key,
)
from app.bff.settings import BffSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.helpers import get_closed_local_port


class _CountingAuthProxy:
    """Local HTTP proxy to real Supabase Auth that records calls and can override responses."""

    def __init__(
        self,
        *,
        target_url: str,
        handler_fn: (
            Callable[
                [str, str, dict[str, Any] | None, str | None],
                tuple[int, bytes, str] | None,
            ]
            | None
        ) = None,
    ) -> None:
        self._target_url = target_url.rstrip("/")
        self._handler_fn = handler_fn
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._requests: list[tuple[str, str, dict[str, Any] | None, str | None]] = []
        self._stall = False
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
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, parsed_body, auth_header))
                    stall = outer._stall
                    fn = outer._handler_fn
                    target = outer._target_url

                if stall:
                    outer._stop_event.wait(timeout=10.0)
                    return

                override: tuple[int, bytes, str] | None = None
                if fn is not None:
                    override = fn(self.command, self.path, parsed_body, auth_header)

                if override is not None:
                    status, body, content_type = override
                else:
                    fwd_headers: dict[str, str] = {}
                    if auth_header is not None:
                        fwd_headers["Authorization"] = auth_header
                    ct = self.headers.get("Content-Type")
                    if ct is not None:
                        fwd_headers["Content-Type"] = ct
                    with httpx2.Client(timeout=10.0, trust_env=False) as client:
                        resp = client.request(
                            self.command,
                            f"{target}{self.path}",
                            content=raw_body or None,
                            headers=fwd_headers,
                        )
                    status = resp.status_code
                    body = resp.content
                    content_type = resp.headers.get("content-type", "application/json")

                self.send_response(status)
                if status != 204:
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if status != 204 and body:
                    self.wfile.write(body)

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, dict[str, Any] | None, str | None]]:
        with self._lock:
            return list(self._requests)

    def reset_requests(self) -> None:
        with self._lock:
            self._requests.clear()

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


class _StubCoreApi:
    """Minimal HTTP core API stub used by BFF logout/replace tests."""

    def __init__(self, *, auth_url: str) -> None:
        from app.api.auth import AccessTokenVerifier, JwksKeyStore

        self._jwks = JwksKeyStore(
            f"{auth_url.rstrip('/')}/.well-known/jwks.json",
            timeout_seconds=3.0,
        )
        self._verifier = AccessTokenVerifier(self._jwks)
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path == "/api/config":
                    body = json.dumps({"sample_mode": True}).encode("utf-8")
                    self._send(200, body)
                    return
                if self.path == "/api/me":
                    auth_header = self.headers.get("Authorization")
                    try:
                        from app.api.auth import extract_bearer_token

                        token = extract_bearer_token(auth_header)
                        user = outer._verifier.verify(token)
                    except Exception:
                        body = json.dumps(
                            {
                                "code": "not_authenticated",
                                "message": "Authentication required.",
                                "fields": [],
                            }
                        ).encode("utf-8")
                        self._send(401, body)
                        return
                    self._send(200, user.model_dump_json().encode("utf-8"))
                    return
                body = json.dumps(
                    {"code": "not_found", "message": "Not found.", "fields": []}
                ).encode("utf-8")
                self._send(404, body)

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
def _auth_proxy(
    *,
    target_url: str,
    handler_fn: (
        Callable[
            [str, str, dict[str, Any] | None, str | None],
            tuple[int, bytes, str] | None,
        ]
        | None
    ) = None,
) -> Iterator[_CountingAuthProxy]:
    proxy = _CountingAuthProxy(target_url=target_url, handler_fn=handler_fn)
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


def _unique_email(prefix: str = "logout") -> str:
    return f"{prefix}-{uuid.uuid4().hex}@example.com"


def _cookie_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"session={token}"}


def _json_resp(status: int, payload: Any) -> tuple[int, bytes, str]:
    return (status, json.dumps(payload).encode("utf-8"), "application/json")


def _make_settings(
    *,
    redis_url: str,
    api_url: str,
    auth_url: str,
    cookie_secure: bool = False,
    auth_timeout_seconds: float = 10.0,
    redis_connect_timeout_seconds: float = 2.0,
    redis_socket_timeout_seconds: float = 2.0,
    refresh_lock_ttl_seconds: float = 12.0,
    refresh_lock_wait_timeout_seconds: float = 13.0,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        cookie_secure=cookie_secure,
        auth_timeout_seconds=auth_timeout_seconds,
        redis_connect_timeout_seconds=redis_connect_timeout_seconds,
        redis_socket_timeout_seconds=redis_socket_timeout_seconds,
        refresh_lock_ttl_seconds=refresh_lock_ttl_seconds,
        refresh_lock_wait_timeout_seconds=refresh_lock_wait_timeout_seconds,
    )


def _attach_protected_probe(app: FastAPI, path: str = "/bff/__test-me") -> None:
    @app.get(path)
    def probe(
        user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
    ) -> JSONResponse:
        res = user_api.get("/api/me")
        return JSONResponse(status_code=res.status_code, content=res.data)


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


def _extract_session_cookie(response: Any, *, secure: bool) -> str:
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


def _assert_cleared_cookie(response: Any, *, secure: bool) -> None:
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1, f"Expected 1 Set-Cookie header, got {headers!r}"
    name, value, attrs = _parse_set_cookie(headers[0])
    assert name == "session"
    assert value in {"", '""'}
    assert attrs.get("path") == "/bff"
    assert attrs.get("httponly") is True
    same_site = attrs.get("samesite")
    assert isinstance(same_site, str) and same_site.lower() == "lax"
    assert attrs.get("max-age") == "0"
    if secure:
        assert attrs.get("secure") is True
    else:
        assert "secure" not in attrs


def _assert_error(response: Any, *, status: int, code: str) -> dict[str, Any]:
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


def _read_session(raw_redis: redis.Redis, token: str) -> SessionData | None:
    raw = raw_redis.get(session_key(token))
    if not isinstance(raw, str):
        return None
    return SessionData.from_json(raw)


def _mutate_session(
    raw_redis: redis.Redis,
    token: str,
    *,
    access_token: str | None = None,
    expires_at: datetime | None = None,
) -> SessionData:
    key = session_key(token)
    raw = raw_redis.get(key)
    assert isinstance(raw, str)
    current = SessionData.from_json(raw)
    updated = SessionData(
        user=current.user,
        access_token=current.access_token if access_token is None else access_token,
        refresh_token=current.refresh_token,
        access_token_expires_at=(
            current.access_token_expires_at if expires_at is None else expires_at
        ),
    )
    assert raw_redis.set(key, updated.to_json(), xx=True, keepttl=True) is True
    return updated


def _assert_refresh_token_rejected_by_real_auth(auth_url: str, refresh_token: str) -> None:
    with AuthClient(auth_url) as client:
        res = client.post(
            "/token",
            params={"grant_type": "refresh_token"},
            json={"refresh_token": refresh_token},
        )
    assert 400 <= res.status_code < 500, (
        f"Expected refresh token to be rejected, got {res.status_code}"
    )


def _register(
    client: TestClient,
    tokens: list[str],
    *,
    email: str,
    password: str = "ValidPassword123!",
    cookie_secure: bool = False,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    client.cookies.clear()
    res = client.post(
        "/bff/auth/register",
        json={"email": email, "password": password},
        headers=headers,
    )
    client.cookies.clear()
    assert res.status_code == 201, res.text
    token = _extract_session_cookie(res, secure=cookie_secure)
    tokens.append(token)
    user = res.json()
    return token, {"id": str(user["id"]), "email": str(user["email"])}


def _login(
    client: TestClient,
    tokens: list[str],
    *,
    email: str,
    password: str = "ValidPassword123!",
    cookie_secure: bool = False,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    client.cookies.clear()
    res = client.post(
        "/bff/auth/login",
        json={"email": email, "password": password},
        headers=headers,
    )
    client.cookies.clear()
    assert res.status_code == 200, res.text
    token = _extract_session_cookie(res, secure=cookie_secure)
    tokens.append(token)
    user = res.json()
    return token, {"id": str(user["id"]), "email": str(user["email"])}


# ---------------------------------------------------------------------------
# AC-BFF-11: two devices, logout, cookie attributes, repeat/empty/unknown logout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_ac_bff_11_logout_two_devices_clears_cookie_and_revokes_only_current_device(
    cookie_secure: bool,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-11, BFF-10, BFF-06, GEN-08."""
    raw_redis, tokens = redis_cleanup
    email = _unique_email("two-devices")

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
                cookie_secure=cookie_secure,
            )
        )
        _attach_protected_probe(app)

        with caplog.at_level("DEBUG"), TestClient(app) as client:
            token1, user = _register(client, tokens, email=email, cookie_secure=cookie_secure)
            token2, user2 = _login(client, tokens, email=email, cookie_secure=cookie_secure)
            assert user2 == user
            assert token1 != token2

            session1 = _read_session(raw_redis, token1)
            session2 = _read_session(raw_redis, token2)
            assert session1 is not None and session2 is not None

            # Log out Device 1.
            auth_proxy.reset_requests()
            logout1 = client.post("/bff/auth/logout", headers=_cookie_headers(token1))
            assert logout1.status_code == 204, logout1.text
            assert logout1.content == b""
            _assert_cleared_cookie(logout1, secure=cookie_secure)
            assert raw_redis.exists(session_key(token1)) == 0
            assert any(
                method == "POST" and path == "/logout?scope=local"
                for method, path, _body, _auth in auth_proxy.requests
            )

            # Device 1's cookie and refresh token no longer work.
            boot1 = client.get("/bff/bootstrap", headers=_cookie_headers(token1))
            assert boot1.status_code == 200 and boot1.json()["user"] is None
            prot1 = client.get("/bff/__test-me", headers=_cookie_headers(token1))
            _assert_error(prot1, status=401, code="not_authenticated")
            _assert_refresh_token_rejected_by_real_auth(test_auth_url, session1.refresh_token)

            # Device 2 still works and its refresh token still renews cleanly.
            boot2 = client.get("/bff/bootstrap", headers=_cookie_headers(token2))
            assert boot2.status_code == 200 and boot2.json()["user"] == user
            _mutate_session(raw_redis, token2, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            boot2_renewed = client.get("/bff/bootstrap", headers=_cookie_headers(token2))
            assert boot2_renewed.status_code == 200 and boot2_renewed.json()["user"] == user
            session2_after = _read_session(raw_redis, token2)
            assert session2_after is not None
            assert session2_after.refresh_token != session2.refresh_token

            # Second logout, no cookie, and unknown cookie all return 204 and clear cookie
            # without calling auth.
            auth_proxy.reset_requests()
            for hdrs in (
                _cookie_headers(token1),
                {},
                _cookie_headers("unknown-session-token"),
            ):
                res = client.post("/bff/auth/logout", headers=hdrs)
                assert res.status_code == 204
                assert res.content == b""
                _assert_cleared_cookie(res, secure=cookie_secure)
            assert auth_proxy.requests == []

    for secret in (
        token1,
        token2,
        session1.access_token,
        session1.refresh_token,
        session2.access_token,
        session2.refresh_token,
        session2_after.access_token,
        session2_after.refresh_token,
    ):
        assert secret not in caplog.text


# ---------------------------------------------------------------------------
# AC-BFF-11: expired access token renewed before logout (both expiry & skew)
# ---------------------------------------------------------------------------


def test_ac_bff_11_logout_renews_expired_access_token_before_revoking(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-11, BFF-10: expired access token is renewed first, then revoked locally."""
    raw_redis, tokens = redis_cleanup
    rotated_refresh_tokens: list[str] = []

    def capture_refresh(
        method: str,
        path: str,
        body: dict[str, Any] | None,
        auth_header: str | None,
    ) -> tuple[int, bytes, str] | None:
        if method == "POST" and path.startswith("/token?grant_type=refresh_token"):
            with AuthClient(test_auth_url) as client:
                resp = client.post(
                    "/token",
                    params={"grant_type": "refresh_token"},
                    json=body,
                )
            if isinstance(resp.data, dict) and isinstance(resp.data.get("refresh_token"), str):
                rotated_refresh_tokens.append(resp.data["refresh_token"])
            return (
                resp.status_code,
                json.dumps(resp.data).encode("utf-8") if resp.data is not None else b"",
                "application/json",
            )
        _ = auth_header
        return None

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url, handler_fn=capture_refresh) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register(client, tokens, email=_unique_email("expired-logout"))
            session = _read_session(raw_redis, token)
            assert session is not None
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            auth_proxy.reset_requests()

            res = client.post("/bff/auth/logout", headers=_cookie_headers(token))

    assert res.status_code == 204
    _assert_cleared_cookie(res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert [(m, p) for m, p, _b, _a in auth_proxy.requests] == [
        ("POST", "/token?grant_type=refresh_token"),
        ("POST", "/logout?scope=local"),
    ]
    assert len(rotated_refresh_tokens) == 1
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, session.refresh_token)
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, rotated_refresh_tokens[0])


def test_ac_bff_11_logout_handles_clock_skew_by_renewing_once_and_revoking(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-10: unexpired-in-Redis access token rejected with 401/403 renews once and revokes."""
    raw_redis, tokens = redis_cleanup

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register(client, tokens, email=_unique_email("skew-logout"))
            session = _read_session(raw_redis, token)
            assert session is not None
            _mutate_session(
                raw_redis,
                token,
                access_token="stale-access-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            auth_proxy.reset_requests()

            res = client.post("/bff/auth/logout", headers=_cookie_headers(token))

    assert res.status_code == 204
    _assert_cleared_cookie(res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert [(m, p) for m, p, _b, _a in auth_proxy.requests] == [
        ("POST", "/logout?scope=local"),
        ("POST", "/token?grant_type=refresh_token"),
        ("POST", "/logout?scope=local"),
    ]
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, session.refresh_token)


# ---------------------------------------------------------------------------
# AC-BFF-11: auth down or refusing -> 204, deletes session, at most ONE call
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["unreachable", "stall", "error_500"])
def test_ac_bff_11_logout_with_auth_down_and_fresh_token_returns_204_with_single_call(
    mode: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-11, BFF-10: fresh token + auth failure -> 204, Redis deleted, <=1 auth call."""
    raw_redis, tokens = redis_cleanup

    def fail_500(
        _m: str, _p: str, _b: dict[str, Any] | None, _a: str | None
    ) -> tuple[int, bytes, str]:
        return _json_resp(500, {"error_code": "unexpected_failure", "msg": "boom"})

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(
            target_url=test_auth_url,
            handler_fn=fail_500 if mode == "error_500" else None,
        ) as auth_proxy,
    ):
        healthy_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(healthy_app) as client:
            token, _user = _register(client, tokens, email=_unique_email(f"auth-down-{mode}"))

        if mode == "unreachable":
            target_url = f"http://127.0.0.1:{get_closed_local_port()}"
        else:
            auth_proxy.set_stall(mode == "stall")
            target_url = auth_proxy.url
        auth_proxy.reset_requests()

        down_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=target_url,
                auth_timeout_seconds=0.25,
            )
        )
        with TestClient(down_app) as client:
            start = time.monotonic()
            res = client.post("/bff/auth/logout", headers=_cookie_headers(token))
            elapsed = time.monotonic() - start

    assert res.status_code == 204
    _assert_cleared_cookie(res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert elapsed < 1.0
    if mode != "unreachable":
        assert len(auth_proxy.requests) == 1


@pytest.mark.parametrize("mode", ["unreachable", "stall", "error_500", "error_400"])
def test_ac_bff_11_logout_with_auth_down_and_expired_token_returns_204_with_single_call(
    mode: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-11, BFF-10: expired token + auth failure -> 204, Redis deleted, <=1 auth call."""
    raw_redis, tokens = redis_cleanup

    def maybe_fail(
        _m: str, _p: str, _b: dict[str, Any] | None, _a: str | None
    ) -> tuple[int, bytes, str] | None:
        if mode == "error_500":
            return _json_resp(500, {"error_code": "unexpected_failure", "msg": "boom"})
        if mode == "error_400":
            return _json_resp(400, {"error_code": "refresh_token_not_found", "msg": "gone"})
        return None

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url, handler_fn=maybe_fail) as auth_proxy,
    ):
        healthy_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(healthy_app) as client:
            token, _user = _register(client, tokens, email=_unique_email(f"exp-down-{mode}"))
        _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))

        if mode == "unreachable":
            target_url = f"http://127.0.0.1:{get_closed_local_port()}"
        else:
            auth_proxy.set_stall(mode == "stall")
            target_url = auth_proxy.url
        auth_proxy.reset_requests()

        down_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=target_url,
                auth_timeout_seconds=0.25,
            )
        )
        with TestClient(down_app) as client:
            start = time.monotonic()
            res = client.post("/bff/auth/logout", headers=_cookie_headers(token))
            elapsed = time.monotonic() - start

    assert res.status_code == 204
    _assert_cleared_cookie(res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert elapsed < 1.0
    if mode != "unreachable":
        assert len(auth_proxy.requests) == 1


# ---------------------------------------------------------------------------
# BFF-10: Redis down on logout -> 503, does not clear cookie or delete session
# ---------------------------------------------------------------------------


def test_logout_with_redis_down_returns_503_and_keeps_cookie_and_session(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-10: Redis unavailable on logout returns 503 and does not claim success."""
    raw_redis, tokens = redis_cleanup

    with _core_api_stub(auth_url=test_auth_url) as core_api:
        healthy_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(healthy_app) as client:
            token, _user = _register(client, tokens, email=_unique_email("redis-down-logout"))

        down_app = create_bff_app(
            settings=_make_settings(
                redis_url=f"redis://127.0.0.1:{get_closed_local_port()}/0",
                api_url=core_api.url,
                auth_url=test_auth_url,
                redis_connect_timeout_seconds=0.25,
                redis_socket_timeout_seconds=0.25,
            )
        )
        with TestClient(down_app) as client:
            res = client.post("/bff/auth/logout", headers=_cookie_headers(token))

    _assert_error(res, status=503, code="service_unavailable")
    assert res.headers.get_list("set-cookie") == []
    assert raw_redis.exists(session_key(token)) == 1


# ---------------------------------------------------------------------------
# BFF-11: Origin check covers logout
# ---------------------------------------------------------------------------


def test_origin_check_covers_logout(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: mismatched Origin on logout returns 403 and keeps session intact."""
    raw_redis, tokens = redis_cleanup

    with _core_api_stub(auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app, base_url="http://app.example:8080") as client:
            token, user = _register(client, tokens, email=_unique_email("origin-logout"))

            blocked = client.post(
                "/bff/auth/logout",
                headers={**_cookie_headers(token), "Origin": "http://evil.example"},
            )
            _assert_error(blocked, status=403, code="origin_mismatch")
            assert blocked.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1
            boot = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            assert boot.status_code == 200 and boot.json()["user"] == user

            allowed = client.post(
                "/bff/auth/logout",
                headers={**_cookie_headers(token), "Origin": "http://app.example:8080"},
            )
            assert allowed.status_code == 204
            _assert_cleared_cookie(allowed, secure=False)
            assert raw_redis.exists(session_key(token)) == 0


# ---------------------------------------------------------------------------
# AC-BFF-10: replacing a valid session on login and register
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "scenario",
    ["same_user_login", "other_user_login", "new_user_register", "expired_old_login"],
)
def test_ac_bff_10_sign_in_replaces_existing_session_without_affecting_other_device(
    scenario: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-10, BFF-09: login and register replace existing valid session cleanly."""
    raw_redis, tokens = redis_cleanup
    email_a = _unique_email("replace-a")
    email_b = _unique_email("replace-b")

    with _core_api_stub(auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            old_token, user_a = _register(client, tokens, email=email_a)
            device2_token, _ = _login(client, tokens, email=email_a)
            if scenario == "other_user_login":
                other_token, user_b = _register(client, tokens, email=email_b)
                _ = other_token
            else:
                user_b = user_a

            old_session = _read_session(raw_redis, old_token)
            assert old_session is not None
            if scenario == "expired_old_login":
                _mutate_session(
                    raw_redis,
                    old_token,
                    expires_at=datetime.now(UTC) - timedelta(seconds=10),
                )

            if scenario == "same_user_login" or scenario == "expired_old_login":
                new_token, new_user = _login(
                    client, tokens, email=email_a, headers=_cookie_headers(old_token)
                )
                assert new_user == user_a
            elif scenario == "other_user_login":
                new_token, new_user = _login(
                    client, tokens, email=email_b, headers=_cookie_headers(old_token)
                )
                assert new_user == user_b
            else:
                new_token, new_user = _register(
                    client, tokens, email=email_b, headers=_cookie_headers(old_token)
                )
                assert new_user["email"] == email_b

            assert new_token != old_token
            assert raw_redis.exists(session_key(old_token)) == 0
            assert raw_redis.exists(session_key(new_token)) == 1

            old_boot = client.get("/bff/bootstrap", headers=_cookie_headers(old_token))
            assert old_boot.status_code == 200 and old_boot.json()["user"] is None
            _assert_refresh_token_rejected_by_real_auth(test_auth_url, old_session.refresh_token)

            new_boot = client.get("/bff/bootstrap", headers=_cookie_headers(new_token))
            assert new_boot.status_code == 200 and new_boot.json()["user"] == new_user

            # Original user's second device keeps working.
            d2_boot = client.get("/bff/bootstrap", headers=_cookie_headers(device2_token))
            assert d2_boot.status_code == 200 and d2_boot.json()["user"] == user_a


# ---------------------------------------------------------------------------
# BFF-09: failed sign-in leaves old session and cookie working
# ---------------------------------------------------------------------------


def test_failed_sign_in_leaves_old_session_and_cookie_working(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-09: failed login/register never ends or clears the existing session."""
    raw_redis, tokens = redis_cleanup
    email = _unique_email("keep-old")

    with _core_api_stub(auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app, base_url="http://app.example:8080") as client:
            token, user = _register(client, tokens, email=email)
            session = _read_session(raw_redis, token)
            assert session is not None

            wrong_pw = client.post(
                "/bff/auth/login",
                json={"email": email, "password": "WrongPassword123!"},
                headers=_cookie_headers(token),
            )
            _assert_error(wrong_pw, status=401, code="invalid_credentials")
            assert wrong_pw.headers.get_list("set-cookie") == []

            dup_reg = client.post(
                "/bff/auth/register",
                json={"email": email, "password": "ValidPassword123!"},
                headers=_cookie_headers(token),
            )
            _assert_error(dup_reg, status=409, code="email_taken")
            assert dup_reg.headers.get_list("set-cookie") == []

            bad_reg = client.post(
                "/bff/auth/register",
                json={"email": _unique_email("short"), "password": "short"},
                headers=_cookie_headers(token),
            )
            assert bad_reg.status_code == 422
            assert bad_reg.headers.get_list("set-cookie") == []

            bad_origin = client.post(
                "/bff/auth/login",
                json={"email": email, "password": "ValidPassword123!"},
                headers={**_cookie_headers(token), "Origin": "http://evil.example"},
            )
            _assert_error(bad_origin, status=403, code="origin_mismatch")
            assert bad_origin.headers.get_list("set-cookie") == []

        # Redis down during sign-in -> 503, old session untouched.
        down_app = create_bff_app(
            settings=_make_settings(
                redis_url=f"redis://127.0.0.1:{get_closed_local_port()}/0",
                api_url=core_api.url,
                auth_url=test_auth_url,
                redis_connect_timeout_seconds=0.25,
                redis_socket_timeout_seconds=0.25,
            )
        )
        with TestClient(down_app) as client:
            redis_down = client.post(
                "/bff/auth/login",
                json={"email": email, "password": "ValidPassword123!"},
                headers=_cookie_headers(token),
            )
            _assert_error(redis_down, status=503, code="service_unavailable")
            assert redis_down.headers.get_list("set-cookie") == []

        # Original session and refresh token still work.
        verify_app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(verify_app) as client:
            assert raw_redis.exists(session_key(token)) == 1
            boot = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            assert boot.status_code == 200 and boot.json()["user"] == user
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            boot2 = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            assert boot2.status_code == 200 and boot2.json()["user"] == user


# ---------------------------------------------------------------------------
# BFF-09: failure while ending old session still lets new sign-in succeed
# ---------------------------------------------------------------------------


def test_replace_session_still_succeeds_when_ending_old_session_fails(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BFF-09: auth or Redis failure ending old session does not fail the new sign-in."""
    raw_redis, tokens = redis_cleanup
    email = _unique_email("end-fail")

    def fail_logout(
        method: str, path: str, _b: dict[str, Any] | None, _a: str | None
    ) -> tuple[int, bytes, str] | None:
        if method == "POST" and path.startswith("/logout"):
            return _json_resp(500, {"error_code": "unexpected_failure", "msg": "boom"})
        return None

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url, handler_fn=fail_logout) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            old_token, user = _register(client, tokens, email=email)
            new_token, new_user = _login(
                client, tokens, email=email, headers=_cookie_headers(old_token)
            )
            assert new_user == user
            assert new_token != old_token
            assert raw_redis.exists(session_key(old_token)) == 0
            assert raw_redis.exists(session_key(new_token)) == 1
            boot = client.get("/bff/bootstrap", headers=_cookie_headers(new_token))
            assert boot.status_code == 200 and boot.json()["user"] == user

            # Simulate SessionStoreError during end_session after new session was created.
            def boom_end_session(**_kwargs: Any) -> None:
                raise SessionStoreError("Redis down", cause_name="ConnectionError")

            monkeypatch.setattr(bff_auth, "end_session", boom_end_session)
            newer_token, newer_user = _login(
                client, tokens, email=email, headers=_cookie_headers(new_token)
            )
            assert newer_user == user
            assert newer_token != new_token
            assert raw_redis.exists(session_key(newer_token)) == 1
            boot2 = client.get("/bff/bootstrap", headers=_cookie_headers(newer_token))
            assert boot2.status_code == 200 and boot2.json()["user"] == user


# ---------------------------------------------------------------------------
# Race safety between end_session and renew_session (real Redis + real Auth)
# ---------------------------------------------------------------------------


def test_race_logout_waits_for_renewal_lock_and_revokes_rotated_token(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-10: logout waits for renewal holding the lock, then revokes the new refresh token."""
    raw_redis, tokens = redis_cleanup
    entered = threading.Event()
    release = threading.Event()
    rotated_rt: list[str] = []

    def gated_refresh(
        method: str, path: str, body: dict[str, Any] | None, _a: str | None
    ) -> tuple[int, bytes, str] | None:
        if method == "POST" and path.startswith("/token?grant_type=refresh_token"):
            with AuthClient(test_auth_url) as client:
                resp = client.post("/token", params={"grant_type": "refresh_token"}, json=body)
            if isinstance(resp.data, dict) and isinstance(resp.data.get("refresh_token"), str):
                rotated_rt.append(resp.data["refresh_token"])
            entered.set()
            release.wait(timeout=5.0)
            return (
                resp.status_code,
                json.dumps(resp.data).encode("utf-8") if resp.data is not None else b"",
                "application/json",
            )
        return None

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url, handler_fn=gated_refresh) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as pool:
            token, _user = _register(client, tokens, email=_unique_email("race-lock"))
            initial_session = _read_session(raw_redis, token)
            assert initial_session is not None
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            auth_proxy.reset_requests()

            renew_future = pool.submit(client.get, "/bff/bootstrap", headers=_cookie_headers(token))
            assert entered.wait(timeout=2.0)
            logout_future = pool.submit(
                client.post, "/bff/auth/logout", headers=_cookie_headers(token)
            )
            release.set()
            _renew_res = renew_future.result(timeout=5.0)
            logout_res = logout_future.result(timeout=5.0)

    assert logout_res.status_code == 204
    _assert_cleared_cookie(logout_res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert len(rotated_rt) == 1
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, initial_session.refresh_token)
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, rotated_rt[0])


def test_race_slow_zombie_renewal_does_not_resurrect_session_or_leave_working_token(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-10: zombie renewal after lock expiry neither resurrects session nor leaves live RT."""
    raw_redis, tokens = redis_cleanup
    entered = threading.Event()
    release = threading.Event()
    rotated_rt: list[str] = []

    def gated_refresh(
        method: str, path: str, body: dict[str, Any] | None, _a: str | None
    ) -> tuple[int, bytes, str] | None:
        if method == "POST" and path.startswith("/token?grant_type=refresh_token"):
            with AuthClient(test_auth_url) as client:
                resp = client.post("/token", params={"grant_type": "refresh_token"}, json=body)
            if isinstance(resp.data, dict) and isinstance(resp.data.get("refresh_token"), str):
                rotated_rt.append(resp.data["refresh_token"])
            entered.set()
            release.wait(timeout=5.0)
            return (
                resp.status_code,
                json.dumps(resp.data).encode("utf-8") if resp.data is not None else b"",
                "application/json",
            )
        return None

    with (
        _core_api_stub(auth_url=test_auth_url) as core_api,
        _auth_proxy(target_url=test_auth_url, handler_fn=gated_refresh) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
                refresh_lock_ttl_seconds=0.15,
                refresh_lock_wait_timeout_seconds=2.0,
            )
        )
        with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
            token, _user = _register(client, tokens, email=_unique_email("race-zombie"))
            initial_session = _read_session(raw_redis, token)
            assert initial_session is not None
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            auth_proxy.reset_requests()

            renew_future = pool.submit(client.get, "/bff/bootstrap", headers=_cookie_headers(token))
            assert entered.wait(timeout=2.0)
            # Wait just past the 0.15s lock TTL so logout acquires the lock while renewal sleeps.
            time.sleep(0.2)
            logout_res = client.post("/bff/auth/logout", headers=_cookie_headers(token))
            release.set()
            renew_res = renew_future.result(timeout=5.0)

    assert logout_res.status_code == 204
    _assert_cleared_cookie(logout_res, secure=False)
    assert renew_res.status_code == 200 and renew_res.json()["user"] is None
    _assert_cleared_cookie(renew_res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0
    assert len(rotated_rt) >= 1
    _assert_refresh_token_rejected_by_real_auth(test_auth_url, initial_session.refresh_token)
    for rt in rotated_rt:
        _assert_refresh_token_rejected_by_real_auth(test_auth_url, rt)
