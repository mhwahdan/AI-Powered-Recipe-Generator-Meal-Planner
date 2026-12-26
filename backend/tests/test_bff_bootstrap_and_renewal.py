import hashlib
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
from urllib.parse import urlsplit

import pytest
import redis
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from app.api.main import create_app as create_api_app
from app.api.settings import ApiSettings
from app.bff.access import require_user_core_api
from app.bff.clients import AuthClient
from app.bff.main import create_app as create_bff_app
from app.bff.renewal import UserCoreApi
from app.bff.sessions import (
    SESSION_LOCK_KEY_PREFIX,
    SessionData,
    SessionStore,
    session_key,
    session_lock_key,
)
from app.bff.settings import BffSettings
from app.db.settings import DatabaseSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from app.shared.schemas import User
from tests.helpers import get_closed_local_port


class _CoreApiBridge:
    """Expose a real FastAPI core API app over localhost HTTP and record requests."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._client = TestClient(app, raise_server_exceptions=False)
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                auth_header = self.headers.get("Authorization")
                path_only = urlsplit(self.path).path
                with outer._lock:
                    outer._requests.append((self.command, path_only, auth_header))
                headers: dict[str, str] = {}
                if auth_header is not None:
                    headers["Authorization"] = auth_header
                content_type = self.headers.get("Content-Type")
                if content_type is not None:
                    headers["Content-Type"] = content_type
                response = outer._client.request(
                    self.command,
                    self.path,
                    content=body or None,
                    headers=headers,
                )
                resp_body = response.content
                self.send_response(response.status_code)
                resp_content_type = response.headers.get("content-type")
                if resp_content_type and response.status_code != 204:
                    self.send_header("Content-Type", resp_content_type)
                if response.status_code != 204:
                    self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                if response.status_code != 204 and resp_body:
                    self.wfile.write(resp_body)

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

            def do_PUT(self) -> None:
                self._handle()

            def do_DELETE(self) -> None:
                self._handle()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, str | None]]:
        with self._lock:
            return list(self._requests)

    def reset_requests(self) -> None:
        with self._lock:
            self._requests.clear()

    def start(self) -> None:
        self._client.__enter__()
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
        self._client.__exit__(None, None, None)


class _CountingProxyServer:
    """Transparent local HTTP proxy that counts calls and can forward or override responses."""

    def __init__(
        self,
        *,
        target_url: str | None = None,
        handler_fn: (
            Callable[[str, str, dict[str, Any] | None, str | None], tuple[int, bytes, str] | None]
            | None
        ) = None,
    ) -> None:
        self._target_url = target_url.rstrip("/") if target_url else None
        self._handler_fn = handler_fn
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._requests: list[tuple[str, str, dict[str, Any] | None, str | None]] = []
        self._stall = False
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                import httpx2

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
                elif target is not None:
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
                else:
                    status = 500
                    body = b'{"error_code":"unexpected_failure","msg":"no handler"}'
                    content_type = "application/json"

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

            def do_PUT(self) -> None:
                self._handle()

            def do_DELETE(self) -> None:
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


@contextmanager
def _core_api_bridge(
    *,
    database_url: URL,
    auth_url: str,
    gemini_api_key: str = "",
) -> Iterator[_CoreApiBridge]:
    api_app = create_api_app(
        settings=ApiSettings(
            database=DatabaseSettings(url=database_url),
            gemini_api_key=gemini_api_key,
            auth_url=auth_url,
        )
    )
    bridge = _CoreApiBridge(api_app)
    bridge.start()
    try:
        yield bridge
    finally:
        bridge.stop()


@contextmanager
def _proxy_server(
    *,
    target_url: str | None = None,
    handler_fn: (
        Callable[[str, str, dict[str, Any] | None, str | None], tuple[int, bytes, str] | None]
        | None
    ) = None,
) -> Iterator[_CountingProxyServer]:
    server = _CountingProxyServer(target_url=target_url, handler_fn=handler_fn)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _json_resp(status: int, payload: Any) -> tuple[int, bytes, str]:
    return (status, json.dumps(payload).encode("utf-8"), "application/json")


def _auth_token_resp(
    *,
    user_id: str,
    email: str,
    access_token: str,
    refresh_token: str,
    expires_in: int = 600,
) -> tuple[int, bytes, str]:
    return _json_resp(
        200,
        {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": expires_in,
            "user": {"id": user_id, "email": email},
        },
    )


def _unique_email(prefix: str = "boot") -> str:
    return f"{prefix}-{uuid.uuid4().hex}@example.com"


def _cookie_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"session={token}"}


def _make_bff_settings(
    *,
    redis_url: str,
    api_url: str,
    auth_url: str,
    cookie_secure: bool = False,
    demo_account_enabled: bool = True,
    api_timeout_seconds: float = 100.0,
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
        demo_account_enabled=demo_account_enabled,
        api_timeout_seconds=api_timeout_seconds,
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


def _register_session(
    client: TestClient,
    tokens: list[str],
    *,
    prefix: str = "boot",
) -> tuple[str, dict[str, str]]:
    email = _unique_email(prefix)
    password = "ValidPassword123!"
    res = client.post("/bff/auth/register", json={"email": email, "password": password})
    assert res.status_code == 201, res.text
    set_cookie = res.headers.get_list("set-cookie")[0]
    _name, token, _attrs = _parse_set_cookie(set_cookie)
    tokens.append(token)
    user = res.json()
    assert isinstance(user, dict)
    return token, {"id": str(user["id"]), "email": str(user["email"])}


def _mutate_session(
    raw_redis: redis.Redis,
    token: str,
    *,
    access_token: str | None = None,
    refresh_token: str | None = None,
    expires_at: datetime | None = None,
) -> SessionData:
    key = session_key(token)
    raw = raw_redis.get(key)
    assert isinstance(raw, str)
    current = SessionData.from_json(raw)
    updated = SessionData(
        user=current.user,
        access_token=current.access_token if access_token is None else access_token,
        refresh_token=current.refresh_token if refresh_token is None else refresh_token,
        access_token_expires_at=(
            current.access_token_expires_at if expires_at is None else expires_at
        ),
    )
    assert raw_redis.set(key, updated.to_json(), xx=True, keepttl=True) is True
    return updated


def _read_session(raw_redis: redis.Redis, token: str) -> SessionData | None:
    raw = raw_redis.get(session_key(token))
    if not isinstance(raw, str):
        return None
    return SessionData.from_json(raw)


# ---------------------------------------------------------------------------
# Bootstrap unauthenticated & unknown cookie (BFF-12)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gemini_key", "expected_sample_mode", "demo_enabled"),
    [
        ("", True, True),
        ("example-gemini-key", False, False),
    ],
)
def test_bootstrap_without_session_returns_null_user_and_skips_auth_and_me(
    gemini_key: str,
    expected_sample_mode: bool,
    demo_enabled: bool,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """BFF-12: bootstrap without cookie returns 200 null user without calling auth or /api/me."""
    with (
        _core_api_bridge(
            database_url=test_database_url,
            auth_url=test_auth_url,
            gemini_api_key=gemini_key,
        ) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
                demo_account_enabled=demo_enabled,
            )
        )
        with TestClient(app) as client:
            no_cookie = client.get("/bff/bootstrap")
            unknown_cookie = client.get(
                "/bff/bootstrap",
                headers=_cookie_headers("nonexistent-session-token"),
            )

    for res in (no_cookie, unknown_cookie):
        assert res.status_code == 200, res.text
        assert res.json() == {
            "user": None,
            "demo_account_enabled": demo_enabled,
            "sample_mode": expected_sample_mode,
        }
        assert res.headers.get_list("set-cookie") == []

    assert auth_proxy.requests == []
    called_paths = [path for _method, path, _auth in core_api.requests]
    assert called_paths == ["/api/config", "/api/config"]
    assert "/api/me" not in called_paths


# ---------------------------------------------------------------------------
# Bootstrap signed-in happy path (BFF-12, BFF-07, GEN-08)
# ---------------------------------------------------------------------------


def test_bootstrap_signed_in_calls_me_and_hides_tokens(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BFF-12, BFF-07, GEN-08: bootstrap returns user from GET /api/me without leaking tokens."""
    raw_redis, tokens = redis_cleanup
    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            token, user = _register_session(client, tokens)
            stored = _read_session(raw_redis, token)
            assert stored is not None
            auth_proxy.reset_requests()
            core_api.reset_requests()
            res = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert res.status_code == 200, res.text
    assert res.json() == {
        "user": user,
        "demo_account_enabled": True,
        "sample_mode": True,
    }
    assert res.headers.get_list("set-cookie") == []
    assert auth_proxy.requests == []
    called_paths = [path for _method, path, _auth in core_api.requests]
    assert "/api/config" in called_paths
    assert "/api/me" in called_paths
    for secret in (token, stored.access_token, stored.refresh_token):
        assert secret not in res.text
        assert secret not in caplog.text


def test_bootstrap_returns_user_from_api_me_not_redis(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-12: bootstrap uses the user returned by GET /api/me."""
    _raw_redis, tokens = redis_cleanup
    api_me_user = {"id": str(uuid.uuid4()), "email": "from-api-me@example.com"}

    def fake_core(
        _method: str,
        path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str]:
        if path == "/api/config":
            return _json_resp(200, {"sample_mode": False})
        if path == "/api/me":
            return _json_resp(200, api_me_user)
        return _json_resp(404, {"code": "not_found", "message": "Not found.", "fields": []})

    with _proxy_server(handler_fn=fake_core) as core_proxy:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, reg_user = _register_session(client, tokens)
            assert reg_user["email"] != api_me_user["email"]
            res = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert res.status_code == 200, res.text
    assert res.json() == {
        "user": api_me_user,
        "demo_account_enabled": True,
        "sample_mode": False,
    }


# ---------------------------------------------------------------------------
# Proactive renewal under 30 seconds (BFF-08, BFF-05)
# ---------------------------------------------------------------------------


def test_proactive_renewal_under_30s_saves_new_tokens_and_keeps_ttl(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08, BFF-05: <30s left triggers renewal and preserves TTL; >=30s does not."""
    raw_redis, tokens = redis_cleanup
    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            before = _read_session(raw_redis, token)
            assert before is not None
            assert raw_redis.pexpire(session_key(token), 120_000) is True
            auth_proxy.reset_requests()

            # 60s left -> no renewal.
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(seconds=60))
            res_fresh = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            assert res_fresh.status_code == 200
            assert res_fresh.json()["user"] == user
            assert auth_proxy.requests == []

            # 20s left -> proactive renewal.
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(seconds=20))
            res_renewed = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert res_renewed.status_code == 200, res_renewed.text
    assert res_renewed.json()["user"] == user
    assert len(auth_proxy.requests) == 1
    assert auth_proxy.requests[0][0] == "POST"
    assert auth_proxy.requests[0][1] == "/token?grant_type=refresh_token"

    after = _read_session(raw_redis, token)
    assert after is not None
    assert after.access_token != before.access_token
    assert after.refresh_token != before.refresh_token
    assert after.access_token_expires_at > datetime.now(UTC) + timedelta(seconds=60)

    remaining_ms = raw_redis.pttl(session_key(token))
    assert isinstance(remaining_ms, int)
    assert 90_000 <= remaining_ms <= 120_000


# ---------------------------------------------------------------------------
# Reactive renewal on core API 401: renew once, retry once, never more (BFF-08)
# ---------------------------------------------------------------------------


def test_core_api_401_renews_once_and_retries_once_on_real_stack(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: core API 401 with fresh expiry triggers one renewal and one retry."""
    raw_redis, tokens = redis_cleanup
    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            before = _read_session(raw_redis, token)
            assert before is not None
            _mutate_session(
                raw_redis,
                token,
                access_token="invalid-access-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            auth_proxy.reset_requests()
            core_api.reset_requests()
            res = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert res.status_code == 200, res.text
    assert res.json()["user"] == user
    assert len(auth_proxy.requests) == 1
    me_calls = [req for req in core_api.requests if req[1] == "/api/me"]
    assert len(me_calls) == 2

    after = _read_session(raw_redis, token)
    assert after is not None
    assert after.access_token not in {"invalid-access-token", before.access_token}
    assert after.refresh_token != before.refresh_token


@pytest.mark.parametrize("path", ["/bff/bootstrap", "/bff/__test-me"])
def test_core_api_double_401_renews_once_retries_once_and_does_not_loop(
    path: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: repeated 401 from core API stops after 1 renewal + 1 retry without loop."""
    raw_redis, tokens = redis_cleanup

    def always_401_me(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str]:
        if req_path == "/api/config":
            return _json_resp(200, {"sample_mode": True})
        return _json_resp(
            401,
            {
                "code": "not_authenticated",
                "message": "Authentication required.",
                "fields": [],
            },
        )

    with (
        _proxy_server(handler_fn=always_401_me) as core_proxy,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=auth_proxy.url,
            )
        )
        _attach_protected_probe(app)
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            before = _read_session(raw_redis, token)
            assert before is not None
            auth_proxy.reset_requests()
            core_proxy.reset_requests()
            res = client.get(path, headers=_cookie_headers(token))

    _assert_error(res, status=401, code="not_authenticated")
    assert res.headers.get_list("set-cookie") == []
    assert len(auth_proxy.requests) == 1
    me_calls = [req for req in core_proxy.requests if req[1] == "/api/me"]
    assert len(me_calls) == 2

    # Session stays intact with renewed tokens (auth did NOT refuse renewal).
    after = _read_session(raw_redis, token)
    assert after is not None
    assert after.refresh_token != before.refresh_token


@pytest.mark.parametrize(
    ("status", "code"),
    [(404, "not_found"), (422, "validation_error")],
)
def test_non_401_core_api_error_passes_through_without_renewal(
    status: int,
    code: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """GEN-13: non-401 core API errors pass through unchanged without renewal."""
    _raw_redis, tokens = redis_cleanup
    payload = {"code": code, "message": "Problem.", "fields": []}

    def error_core(
        _method: str,
        _path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str]:
        return _json_resp(status, payload)

    with (
        _proxy_server(handler_fn=error_core) as core_proxy,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=auth_proxy.url,
            )
        )
        _attach_protected_probe(app)
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            auth_proxy.reset_requests()
            core_proxy.reset_requests()
            res = client.get("/bff/__test-me", headers=_cookie_headers(token))

    assert res.status_code == status
    assert res.json() == payload
    assert auth_proxy.requests == []
    assert len(core_proxy.requests) == 1


# ---------------------------------------------------------------------------
# AC-BFF-07: 5 concurrent requests across TWO BFF instances sharing Redis
# ---------------------------------------------------------------------------


def test_ac_bff_07_five_concurrent_expired_requests_across_two_bff_instances(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-07, BFF-08, BFF-12, GEN-12: 5 concurrent requests on 2 BFF instances succeed."""
    raw_redis, tokens = redis_cleanup
    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        settings = _make_bff_settings(
            redis_url=test_redis_url,
            api_url=core_api.url,
            auth_url=auth_proxy.url,
        )
        app_a = create_bff_app(settings=settings)
        app_b = create_bff_app(settings=settings)

        with TestClient(app_a) as client_a, TestClient(app_b) as client_b:
            token, user = _register_session(client_a, tokens)
            before = _read_session(raw_redis, token)
            assert before is not None
            assert raw_redis.pexpire(session_key(token), 120_000) is True
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            auth_proxy.reset_requests()

            barrier = threading.Barrier(5)

            def call_bootstrap(idx: int) -> Any:
                target_client = client_a if idx % 2 == 0 else client_b
                barrier.wait(timeout=5.0)
                return target_client.get("/bff/bootstrap", headers=_cookie_headers(token))

            with caplog.at_level("DEBUG"), ThreadPoolExecutor(max_workers=5) as pool:
                responses = list(pool.map(call_bootstrap, range(5)))

            for res in responses:
                assert res.status_code == 200, res.text
                assert res.json() == {
                    "user": user,
                    "demo_account_enabled": True,
                    "sample_mode": True,
                }
                assert before.access_token not in res.text
                assert before.refresh_token not in res.text
                assert token not in res.text

            after_burst = _read_session(raw_redis, token)
            assert after_burst is not None
            assert after_burst.refresh_token != before.refresh_token
            assert after_burst.access_token != before.access_token
            # Shared Redis lock keeps this to one refresh call.
            assert len(auth_proxy.requests) == 1

            remaining_ms = raw_redis.pttl(session_key(token))
            assert isinstance(remaining_ms, int)
            assert 90_000 <= remaining_ms <= 120_000

            # Expire again and verify the session still works after the next renewal.
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            next_res = client_b.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert next_res.status_code == 200, next_res.text
    assert next_res.json()["user"] == user
    after_next = _read_session(raw_redis, token)
    assert after_next is not None
    assert after_next.refresh_token != after_burst.refresh_token
    for secret in (
        token,
        before.access_token,
        before.refresh_token,
        after_burst.access_token,
        after_burst.refresh_token,
        after_next.access_token,
        after_next.refresh_token,
    ):
        assert secret not in caplog.text


# ---------------------------------------------------------------------------
# AC-BFF-08: auth 4xx ends session and clears cookie
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_ac_bff_08_revoked_session_deletes_session_and_clears_cookie(
    cookie_secure: bool,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-08, BFF-08, BFF-12: auth 4xx deletes session and clears cookie."""
    raw_redis, tokens = redis_cleanup
    with _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
                cookie_secure=cookie_secure,
            )
        )
        _attach_protected_probe(app)

        with TestClient(app) as client:
            # Case 1: bootstrap returns 200 with null user and cleared cookie.
            boot_token, _user = _register_session(client, tokens, prefix="revoked-boot")
            boot_session = _read_session(raw_redis, boot_token)
            assert boot_session is not None
            with AuthClient(test_auth_url) as auth_client:
                logout_res = auth_client.post(
                    "/logout",
                    params={"scope": "local"},
                    access_token=boot_session.access_token,
                )
            assert logout_res.status_code == 204
            _mutate_session(
                raw_redis,
                boot_token,
                expires_at=datetime.now(UTC) - timedelta(seconds=10),
            )
            boot_res = client.get("/bff/bootstrap", headers=_cookie_headers(boot_token))

            assert boot_res.status_code == 200, boot_res.text
            assert boot_res.json() == {
                "user": None,
                "demo_account_enabled": True,
                "sample_mode": True,
            }
            _assert_cleared_cookie(boot_res, secure=cookie_secure)
            assert raw_redis.exists(session_key(boot_token)) == 0

            # Case 2: protected endpoint returns 401 not_authenticated and cleared cookie.
            prot_token, _user2 = _register_session(client, tokens, prefix="revoked-prot")
            prot_session = _read_session(raw_redis, prot_token)
            assert prot_session is not None
            with AuthClient(test_auth_url) as auth_client:
                logout_res2 = auth_client.post(
                    "/logout",
                    params={"scope": "local"},
                    access_token=prot_session.access_token,
                )
            assert logout_res2.status_code == 204
            _mutate_session(
                raw_redis,
                prot_token,
                expires_at=datetime.now(UTC) - timedelta(seconds=10),
            )
            prot_res = client.get("/bff/__test-me", headers=_cookie_headers(prot_token))

            _assert_error(prot_res, status=401, code="not_authenticated")
            _assert_cleared_cookie(prot_res, secure=cookie_secure)
            assert raw_redis.exists(session_key(prot_token)) == 0


# ---------------------------------------------------------------------------
# Auth 429 must NOT end session
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/bff/bootstrap", "/bff/__test-me"])
def test_auth_429_returns_503_and_keeps_session(
    path: str,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: 429 from auth returns 503 and does not delete session or clear cookie."""
    raw_redis, tokens = redis_cleanup
    rate_limit = True

    def maybe_429(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        if req_path.startswith("/token?grant_type=refresh_token") and rate_limit:
            return _json_resp(429, {"error_code": "over_request_rate_limit", "msg": "slow down"})
        return None

    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url, handler_fn=maybe_429) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        _attach_protected_probe(app)
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))

            limited = client.get(path, headers=_cookie_headers(token))
            _assert_error(limited, status=503, code="service_unavailable")
            assert limited.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1

            rate_limit = False
            recovered = client.get(path, headers=_cookie_headers(token))

    assert recovered.status_code == 200, recovered.text
    if path == "/bff/bootstrap":
        assert recovered.json()["user"] == user
    else:
        assert recovered.json() == user


# ---------------------------------------------------------------------------
# AC-BFF-09: transient / unusable failures leave session intact and recoverable
# ---------------------------------------------------------------------------


def test_ac_bff_09_core_api_down_returns_503_and_keeps_session(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-09, BFF-08, GEN-13: unreachable core API gives 503 and leaves session working."""
    raw_redis, tokens = redis_cleanup
    closed_port = get_closed_local_port()

    with _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api:
        down_app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=f"http://127.0.0.1:{closed_port}",
                auth_url=test_auth_url,
                api_timeout_seconds=0.25,
            )
        )
        with TestClient(down_app) as client:
            token, user = _register_session(client, tokens)
            res = client.get("/bff/bootstrap", headers=_cookie_headers(token))
        _assert_error(res, status=503, code="service_unavailable")
        assert res.headers.get_list("set-cookie") == []
        assert raw_redis.exists(session_key(token)) == 1

        up_app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(up_app) as client:
            ok = client.get("/bff/bootstrap", headers=_cookie_headers(token))
    assert ok.status_code == 200
    assert ok.json()["user"] == user


def test_ac_bff_09_auth_unreachable_and_timeout_return_503_and_keep_session(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-09, BFF-08, GEN-13: unreachable or stalling auth returns 503 and keeps session."""
    raw_redis, tokens = redis_cleanup
    closed_port = get_closed_local_port()

    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url) as auth_proxy,
    ):
        healthy_app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(healthy_app) as healthy_client:
            token, user = _register_session(healthy_client, tokens)
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))

            # Unreachable auth.
            down_app = create_bff_app(
                settings=_make_bff_settings(
                    redis_url=test_redis_url,
                    api_url=core_api.url,
                    auth_url=f"http://127.0.0.1:{closed_port}",
                    auth_timeout_seconds=0.25,
                )
            )
            with TestClient(down_app) as client:
                res_down = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            _assert_error(res_down, status=503, code="service_unavailable")
            assert res_down.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1

            # Timeout (stalling auth).
            auth_proxy.set_stall(True)
            stall_app = create_bff_app(
                settings=_make_bff_settings(
                    redis_url=test_redis_url,
                    api_url=core_api.url,
                    auth_url=auth_proxy.url,
                    auth_timeout_seconds=0.25,
                )
            )
            with TestClient(stall_app) as client:
                start = time.monotonic()
                res_stall = client.get("/bff/bootstrap", headers=_cookie_headers(token))
                assert time.monotonic() - start < 1.5
            _assert_error(res_stall, status=503, code="service_unavailable")
            assert res_stall.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1

            # Recovers once auth is reachable again.
            auth_proxy.set_stall(False)
            ok = healthy_client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert ok.status_code == 200
    assert ok.json()["user"] == user


@pytest.mark.parametrize("auth_status", [500, 502, 503])
def test_auth_5xx_returns_503_and_keeps_session(
    auth_status: int,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08, GEN-13: 5xx from auth returns 503 and leaves session intact."""
    raw_redis, tokens = redis_cleanup
    fail = True

    def maybe_5xx(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        if req_path.startswith("/token?grant_type=refresh_token") and fail:
            return _json_resp(auth_status, {"error_code": "unexpected_failure", "msg": "boom"})
        return None

    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url, handler_fn=maybe_5xx) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))

            bad = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            _assert_error(bad, status=503, code="service_unavailable")
            assert bad.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1

            fail = False
            ok = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert ok.status_code == 200
    assert ok.json()["user"] == user


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"sentinel-bad-refresh-html", "text/html"),
        (b'{"expires_in":600}', "application/json"),
    ],
)
def test_auth_unusable_refresh_body_returns_500_without_leak_and_keeps_session(
    body: bytes,
    content_type: str,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BFF-08, GEN-04, GEN-08: unusable 200 body leaves session intact and leaks nothing."""
    raw_redis, tokens = redis_cleanup
    corrupt = True

    def maybe_corrupt(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        if req_path.startswith("/token?grant_type=refresh_token") and corrupt:
            return (200, body, content_type)
        return None

    with (
        _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api,
        _proxy_server(target_url=test_auth_url, handler_fn=maybe_corrupt) as auth_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=auth_proxy.url,
            )
        )
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            token, user = _register_session(client, tokens)
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))

            bad = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            _assert_error(bad, status=500, code="internal_error")
            assert bad.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1
            assert "sentinel-bad-refresh-html" not in bad.text
            assert "sentinel-bad-refresh-html" not in caplog.text

            corrupt = False
            ok = client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert ok.status_code == 200
    assert ok.json()["user"] == user


def test_redis_down_returns_503_and_keeps_session_for_recovery(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08, GEN-13: Redis down returns 503 without clearing cookie, recovers afterwards."""
    raw_redis, tokens = redis_cleanup
    closed_port = get_closed_local_port()

    with _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api:
        healthy_app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(healthy_app) as healthy_client:
            token, user = _register_session(healthy_client, tokens)

            down_app = create_bff_app(
                settings=_make_bff_settings(
                    redis_url=f"redis://127.0.0.1:{closed_port}/0",
                    api_url=core_api.url,
                    auth_url=test_auth_url,
                    redis_connect_timeout_seconds=0.25,
                    redis_socket_timeout_seconds=0.25,
                )
            )
            with TestClient(down_app) as down_client:
                down = down_client.get("/bff/bootstrap", headers=_cookie_headers(token))
            _assert_error(down, status=503, code="service_unavailable")
            assert down.headers.get_list("set-cookie") == []
            assert raw_redis.exists(session_key(token)) == 1

            ok = healthy_client.get("/bff/bootstrap", headers=_cookie_headers(token))

    assert ok.status_code == 200
    assert ok.json()["user"] == user


# ---------------------------------------------------------------------------
# Slow/older renewal safety, race-loss safety, and Redis lock invariants
# ---------------------------------------------------------------------------


def test_slow_older_renewal_never_overwrites_newer_tokens(
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: slow older renewal does not overwrite newer tokens and reuses them."""
    raw_redis, tokens = redis_cleanup
    user_id = str(uuid.uuid4())
    email = "race@example.com"
    first_entered = threading.Event()
    release_first = threading.Event()
    call_count = 0
    count_lock = threading.Lock()
    seen_me_tokens: list[str] = []

    def gated_auth(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        nonlocal call_count
        if req_path.startswith("/token?grant_type=refresh_token"):
            with count_lock:
                call_count += 1
                idx = call_count
            if idx == 1:
                first_entered.set()
                release_first.wait(timeout=5.0)
                return _auth_token_resp(
                    user_id=user_id,
                    email=email,
                    access_token="at-old-slow",
                    refresh_token="rt-old-slow",
                )
            return _auth_token_resp(
                user_id=user_id,
                email=email,
                access_token="at-new-winner",
                refresh_token="rt-new-winner",
            )
        return None

    def core_handler(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        auth_header: str | None,
    ) -> tuple[int, bytes, str]:
        if req_path == "/api/config":
            return _json_resp(200, {"sample_mode": True})
        if auth_header is not None:
            seen_me_tokens.append(auth_header)
        return _json_resp(200, {"id": user_id, "email": email})

    with (
        _proxy_server(handler_fn=gated_auth) as auth_proxy,
        _proxy_server(handler_fn=core_handler) as core_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=auth_proxy.url,
                refresh_lock_ttl_seconds=0.15,
                refresh_lock_wait_timeout_seconds=2.0,
            )
        )
        token = app.state.session_store.create(
            SessionData(
                user=User(id=uuid.UUID(user_id), email=email),
                access_token="at-initial",
                refresh_token="rt-initial",
                access_token_expires_at=datetime.now(UTC) - timedelta(seconds=10),
            )
        )
        tokens.append(token)

        with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
            future_a = pool.submit(client.get, "/bff/bootstrap", headers=_cookie_headers(token))
            assert first_entered.wait(timeout=2.0)
            # Wait for the short lock TTL to expire so B takes over and finishes first.
            time.sleep(0.2)
            res_b = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            release_first.set()
            res_a = future_a.result(timeout=5.0)

    assert res_b.status_code == 200
    assert res_a.status_code == 200
    stored = _read_session(raw_redis, token)
    assert stored is not None
    assert stored.access_token == "at-new-winner"
    assert stored.refresh_token == "rt-new-winner"
    assert seen_me_tokens == ["Bearer at-new-winner", "Bearer at-new-winner"]


def test_slow_older_renewal_never_resurrects_deleted_session(
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: slow renewal finishing after session deletion does not recreate the session."""
    raw_redis, tokens = redis_cleanup
    user_id = str(uuid.uuid4())
    email = "deleted@example.com"
    entered = threading.Event()
    release = threading.Event()

    def gated_auth(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        if req_path.startswith("/token?grant_type=refresh_token"):
            entered.set()
            release.wait(timeout=5.0)
            return _auth_token_resp(
                user_id=user_id,
                email=email,
                access_token="at-zombie",
                refresh_token="rt-zombie",
            )
        return None

    def core_handler(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth_header: str | None,
    ) -> tuple[int, bytes, str]:
        if req_path == "/api/config":
            return _json_resp(200, {"sample_mode": True})
        return _json_resp(200, {"id": user_id, "email": email})

    with (
        _proxy_server(handler_fn=gated_auth) as auth_proxy,
        _proxy_server(handler_fn=core_handler) as core_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=auth_proxy.url,
            )
        )
        token = app.state.session_store.create(
            SessionData(
                user=User(id=uuid.UUID(user_id), email=email),
                access_token="at-initial",
                refresh_token="rt-initial",
                access_token_expires_at=datetime.now(UTC) - timedelta(seconds=10),
            )
        )
        tokens.append(token)

        with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(client.get, "/bff/bootstrap", headers=_cookie_headers(token))
            assert entered.wait(timeout=2.0)
            raw_redis.delete(session_key(token))
            release.set()
            res = future.result(timeout=5.0)

    assert res.status_code == 200
    assert res.json()["user"] is None
    _assert_cleared_cookie(res, secure=False)
    assert raw_redis.exists(session_key(token)) == 0


def test_race_loss_on_auth_4xx_uses_newer_tokens_and_keeps_session(
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: losing renewal race with a 4xx does not delete session or clear cookie."""
    raw_redis, tokens = redis_cleanup
    user_id = str(uuid.uuid4())
    email = "raceloss@example.com"
    first_entered = threading.Event()
    release_first = threading.Event()
    call_count = 0
    count_lock = threading.Lock()

    def gated_auth(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth: str | None,
    ) -> tuple[int, bytes, str] | None:
        nonlocal call_count
        if req_path.startswith("/token?grant_type=refresh_token"):
            with count_lock:
                call_count += 1
                idx = call_count
            if idx == 1:
                first_entered.set()
                release_first.wait(timeout=5.0)
                return _json_resp(400, {"error_code": "refresh_token_already_used", "msg": "used"})
            return _auth_token_resp(
                user_id=user_id,
                email=email,
                access_token="at-winner",
                refresh_token="rt-winner",
            )
        return None

    def core_handler(
        _method: str,
        req_path: str,
        _body: dict[str, Any] | None,
        _auth_header: str | None,
    ) -> tuple[int, bytes, str]:
        if req_path == "/api/config":
            return _json_resp(200, {"sample_mode": True})
        return _json_resp(200, {"id": user_id, "email": email})

    with (
        _proxy_server(handler_fn=gated_auth) as auth_proxy,
        _proxy_server(handler_fn=core_handler) as core_proxy,
    ):
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_proxy.url,
                auth_url=auth_proxy.url,
                refresh_lock_ttl_seconds=0.15,
                refresh_lock_wait_timeout_seconds=2.0,
            )
        )
        token = app.state.session_store.create(
            SessionData(
                user=User(id=uuid.UUID(user_id), email=email),
                access_token="at-initial",
                refresh_token="rt-initial",
                access_token_expires_at=datetime.now(UTC) - timedelta(seconds=10),
            )
        )
        tokens.append(token)

        with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
            future_a = pool.submit(client.get, "/bff/bootstrap", headers=_cookie_headers(token))
            assert first_entered.wait(timeout=2.0)
            time.sleep(0.2)
            res_b = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            release_first.set()
            res_a = future_a.result(timeout=5.0)

    assert res_b.status_code == 200
    assert res_a.status_code == 200
    assert res_a.json()["user"] == {"id": user_id, "email": email}
    assert res_a.headers.get_list("set-cookie") == []
    stored = _read_session(raw_redis, token)
    assert stored is not None
    assert stored.access_token == "at-winner"
    assert stored.refresh_token == "rt-winner"


def test_refresh_lock_is_hashed_has_ttl_and_releases_only_for_owner(
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: lock key uses SHA-256, has a TTL, and only its owner can release it."""
    raw_redis, tokens = redis_cleanup
    token = "example-lock-session-token"
    tokens.append(token)
    expected_key = f"{SESSION_LOCK_KEY_PREFIX}{hashlib.sha256(token.encode('utf-8')).hexdigest()}"

    with SessionStore(test_redis_url) as store:
        owner = store.acquire_refresh_lock(token, ttl_seconds=5.0)
        assert owner is not None
        assert session_lock_key(token) == expected_key
        assert raw_redis.exists(expected_key) == 1
        assert token not in expected_key

        pttl = raw_redis.pttl(expected_key)
        assert isinstance(pttl, int)
        assert 100 <= pttl <= 5_000

        # Second acquire fails while held.
        assert store.acquire_refresh_lock(token, ttl_seconds=5.0) is None

        # Wrong owner cannot release the lock.
        assert store.release_refresh_lock(token, "wrong-owner") is False
        assert raw_redis.exists(expected_key) == 1

        # Real owner releases the lock.
        assert store.release_refresh_lock(token, owner) is True
        assert raw_redis.exists(expected_key) == 0


def test_dead_lock_holder_does_not_block_renewal_past_lock_ttl(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: expired lock left by a dead process clears quickly and renewal succeeds."""
    raw_redis, tokens = redis_cleanup
    with _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
                refresh_lock_ttl_seconds=0.5,
                refresh_lock_wait_timeout_seconds=2.0,
            )
        )
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) - timedelta(seconds=10))
            raw_redis.set(session_lock_key(token), "dead-process-owner", px=150)

            start = time.monotonic()
            res = client.get("/bff/bootstrap", headers=_cookie_headers(token))
            elapsed = time.monotonic() - start

    assert res.status_code == 200, res.text
    assert res.json()["user"] == user
    assert elapsed < 1.5
    assert raw_redis.exists(session_lock_key(token)) == 0


# ---------------------------------------------------------------------------
# Reusable dependency auth checks
# ---------------------------------------------------------------------------


def test_require_user_core_api_rejects_missing_or_unknown_cookie(
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """Reusable dependency returns 401 not_authenticated without cookie or unknown session."""
    with _core_api_bridge(database_url=test_database_url, auth_url=test_auth_url) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        _attach_protected_probe(app)
        with TestClient(app) as client:
            missing = client.get("/bff/__test-me")
            unknown = client.get("/bff/__test-me", headers=_cookie_headers("unknown-token"))

    for res in (missing, unknown):
        _assert_error(res, status=401, code="not_authenticated")
        assert res.headers.get_list("set-cookie") == []
    assert core_api.requests == []
