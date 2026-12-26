import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

from app.bff.access import require_session
from app.bff.clients import AuthClient, CoreApiClient, CoreApiError
from app.bff.main import create_app
from app.bff.settings import (
    DEFAULT_API_TIMEOUT_SECONDS,
    DEFAULT_AUTH_TIMEOUT_SECONDS,
    BffSettings,
)
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError
from tests.helpers import get_closed_local_port


class _FakeHttpServer:
    """Configurable local HTTP server standing in for core API or Supabase Auth."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._status = 200
        self._body = b'{"ok":true}'
        self._content_type = "application/json"
        self._stall = False
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, auth_header))
                    stall = outer._stall
                    status = outer._status
                    body = outer._body
                    content_type = outer._content_type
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

    def set_response(
        self,
        *,
        status: int = 200,
        body: bytes = b'{"ok":true}',
        content_type: str = "application/json",
        stall: bool = False,
    ) -> None:
        with self._lock:
            self._status = status
            self._body = body
            self._content_type = content_type
            self._stall = stall

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@contextmanager
def _fake_http_server() -> Iterator[_FakeHttpServer]:
    server = _FakeHttpServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _make_settings(
    *,
    api_url: str = "http://127.0.0.1:8000",
    auth_url: str = "http://127.0.0.1:9999",
    redis_url: str = "redis://127.0.0.1:56379/0",
    api_timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    auth_timeout_seconds: float = DEFAULT_AUTH_TIMEOUT_SECONDS,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        api_timeout_seconds=api_timeout_seconds,
        auth_timeout_seconds=auth_timeout_seconds,
    )


def _assert_service_unavailable(response: Any) -> None:
    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "service_unavailable"
    assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
    assert body["fields"] == []


def test_clients_default_timeouts_and_trust_env_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """SET-07: clients use 100s/10s limits and ignore HTTP_PROXY/HTTPS_PROXY."""
    closed_port = get_closed_local_port()
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{closed_port}")
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{closed_port}")

    with (
        _fake_http_server() as server,
        CoreApiClient(server.url) as api_client,
        AuthClient(server.url) as auth_client,
    ):
        assert api_client.timeout_seconds == 100.0
        assert auth_client.timeout_seconds == 10.0
        assert api_client.trust_env is False
        assert auth_client.trust_env is False

        assert api_client.get("/api/ping").status_code == 200
        assert auth_client.request("GET", "/health").status_code == 200


def test_bff_app_creates_single_clients_and_closes_them_on_shutdown() -> None:
    """SET-07: app creates one client per upstream and closes all resources on shutdown."""
    app = create_app(settings=_make_settings())
    api_client = app.state.core_api_client
    auth_client = app.state.auth_client

    assert isinstance(api_client, CoreApiClient)
    assert isinstance(auth_client, AuthClient)
    assert api_client.timeout_seconds == 100.0
    assert auth_client.timeout_seconds == 10.0
    assert api_client.trust_env is False
    assert auth_client.trust_env is False
    assert api_client.is_closed is False
    assert auth_client.is_closed is False

    with TestClient(app):
        assert app.state.core_api_client is api_client
        assert app.state.auth_client is auth_client
        assert api_client.is_closed is False
        assert auth_client.is_closed is False

    assert api_client.is_closed is True
    assert auth_client.is_closed is True


def test_core_api_client_success_200_and_204() -> None:
    """CoreApiClient handles 200 JSON and 204 empty responses cleanly."""
    with _fake_http_server() as server, CoreApiClient(server.url) as client:
        server.set_response(status=200, body=json.dumps({"sample_mode": True}).encode("utf-8"))
        ok = client.get("/api/config", access_token="example-bearer-token")
        assert ok.status_code == 200
        assert ok.data == {"sample_mode": True}

        server.set_response(status=204, body=b"")
        empty = client.request("DELETE", "/api/items/1")
        assert empty.status_code == 204
        assert empty.data is None

    assert server.requests == [
        ("GET", "/api/config", "Bearer example-bearer-token"),
        ("DELETE", "/api/items/1", None),
    ]


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (401, {"code": "not_authenticated", "message": "Authentication required.", "fields": []}),
        (404, {"code": "not_found", "message": "Recipe not found.", "fields": []}),
        (409, {"code": "recipe_in_use", "message": "Recipe is in a meal plan.", "fields": []}),
        (
            422,
            {
                "code": "validation_error",
                "message": "Invalid input.",
                "fields": [{"field": "servings", "message": "Must be at least 1."}],
            },
        ),
        (502, {"code": "ai_invalid_response", "message": "Unusable answer.", "fields": []}),
        (503, {"code": "ai_unavailable", "message": "Gemini unavailable.", "fields": []}),
        (504, {"code": "ai_timeout", "message": "Gemini timed out.", "fields": []}),
    ],
)
def test_core_api_errors_pass_through_with_status_and_body_unchanged(
    status: int,
    payload: dict[str, Any],
) -> None:
    """GEN-13: core API error responses pass through with exact status and body."""
    with _fake_http_server() as server:
        server.set_response(status=status, body=json.dumps(payload).encode("utf-8"))
        app = create_app(settings=_make_settings(api_url=server.url))
        app.dependency_overrides[require_session] = lambda: None

        @app.get("/bff/__test-proxy")
        def proxy(request: Request) -> JSONResponse:
            result = request.app.state.core_api_client.get("/api/test")
            return JSONResponse(status_code=result.status_code, content=result.data)

        with TestClient(app) as client:
            response = client.get("/bff/__test-proxy")

    assert response.status_code == status
    assert response.json() == payload


@pytest.mark.parametrize(
    ("status", "body", "content_type"),
    [
        (200, b"<html>upstream-raw-secret-body</html>", "text/html"),
        (500, b"<html>upstream-raw-secret-body</html>", "text/html"),
        (502, b"{not valid json upstream-raw-secret-body", "application/json"),
        (500, b'{"detail":"upstream-raw-secret-body"}', "application/json"),
    ],
)
def test_core_api_invalid_json_or_shape_returns_503_without_leaking(
    status: int,
    body: bytes,
    content_type: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-13, GEN-04, GEN-08: invalid core API responses return 503 without leaking body."""
    with _fake_http_server() as server:
        server.set_response(status=status, body=body, content_type=content_type)
        app = create_app(settings=_make_settings(api_url=server.url))
        app.dependency_overrides[require_session] = lambda: None

        @app.get("/bff/__test-proxy-bad")
        def proxy_bad(request: Request) -> Response:
            result = request.app.state.core_api_client.get("/api/test")
            return JSONResponse(status_code=result.status_code, content=result.data)

        with caplog.at_level("DEBUG"), TestClient(app, raise_server_exceptions=False) as client:
            response = client.get("/bff/__test-proxy-bad")

    _assert_service_unavailable(response)
    assert "upstream-raw-secret-body" not in response.text
    assert "upstream-raw-secret-body" not in caplog.text


def test_unreachable_or_stalling_core_api_returns_503_quickly() -> None:
    """GEN-13, SET-07: unreachable or stalling core API returns 503 quickly."""
    closed_port = get_closed_local_port()
    app_unreachable = create_app(
        settings=_make_settings(
            api_url=f"http://127.0.0.1:{closed_port}",
            api_timeout_seconds=0.25,
        )
    )
    app_unreachable.dependency_overrides[require_session] = lambda: None

    @app_unreachable.get("/bff/__test-api-down")
    def api_down(request: Request) -> JSONResponse:
        result = request.app.state.core_api_client.get("/api/me")
        return JSONResponse(status_code=result.status_code, content=result.data)

    with TestClient(app_unreachable) as client:
        start = time.monotonic()
        response = client.get("/bff/__test-api-down")
        assert time.monotonic() - start < 1.0
    _assert_service_unavailable(response)

    with _fake_http_server() as server:
        server.set_response(stall=True)
        app_stall = create_app(
            settings=_make_settings(api_url=server.url, api_timeout_seconds=0.25)
        )
        app_stall.dependency_overrides[require_session] = lambda: None

        @app_stall.get("/bff/__test-api-stall")
        def api_stall(request: Request) -> JSONResponse:
            result = request.app.state.core_api_client.get("/api/me")
            return JSONResponse(status_code=result.status_code, content=result.data)

        with TestClient(app_stall) as client:
            start = time.monotonic()
            response = client.get("/bff/__test-api-stall")
            assert time.monotonic() - start < 1.0
        _assert_service_unavailable(response)


def test_unreachable_or_stalling_auth_returns_503_quickly() -> None:
    """GEN-13, SET-07: unreachable or stalling auth returns 503 quickly."""
    closed_port = get_closed_local_port()
    app_unreachable = create_app(
        settings=_make_settings(
            auth_url=f"http://127.0.0.1:{closed_port}",
            auth_timeout_seconds=0.25,
        )
    )
    app_unreachable.dependency_overrides[require_session] = lambda: None

    @app_unreachable.get("/bff/__test-auth-down")
    def auth_down(request: Request) -> JSONResponse:
        result = request.app.state.auth_client.request("GET", "/health")
        return JSONResponse(status_code=result.status_code, content=result.data)

    with TestClient(app_unreachable) as client:
        start = time.monotonic()
        response = client.get("/bff/__test-auth-down")
        assert time.monotonic() - start < 1.0
    _assert_service_unavailable(response)

    with _fake_http_server() as server:
        server.set_response(stall=True)
        app_stall = create_app(
            settings=_make_settings(auth_url=server.url, auth_timeout_seconds=0.25)
        )
        app_stall.dependency_overrides[require_session] = lambda: None

        @app_stall.get("/bff/__test-auth-stall")
        def auth_stall(request: Request) -> JSONResponse:
            result = request.app.state.auth_client.request("GET", "/health")
            return JSONResponse(status_code=result.status_code, content=result.data)

        with TestClient(app_stall) as client:
            start = time.monotonic()
            response = client.get("/bff/__test-auth-stall")
            assert time.monotonic() - start < 1.0
        _assert_service_unavailable(response)


def test_auth_client_non_json_and_secret_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-08: AuthClient handles non-JSON safely and hides tokens/passwords in repr and logs."""
    password = "example-auth-password-value"
    token = "example-auth-access-token"
    raw_body = "upstream-auth-raw-secret"

    with _fake_http_server() as server:
        server.set_response(status=502, body=raw_body.encode("utf-8"), content_type="text/plain")
        with caplog.at_level("DEBUG"), AuthClient(server.url) as client:
            bad = client.post(
                "/token",
                access_token=token,
                json={"email": "sam@example.com", "password": password},
            )
            assert bad.status_code == 502
            assert bad.data is None
            assert raw_body not in repr(bad)
            assert raw_body not in caplog.text

            server.set_response(
                status=200,
                body=json.dumps({"access_token": token, "refresh_token": password}).encode("utf-8"),
            )
            good = client.post("/token", json={"email": "sam@example.com", "password": password})
            assert good.status_code == 200
            assert token not in repr(good)
            assert password not in repr(good)
            assert token not in repr(client)
            assert password not in repr(client)

    for secret in (password, token, raw_body):
        assert secret not in caplog.text


def test_core_api_client_error_is_app_error_and_redacts_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-08, GEN-13: CoreApiError subclasses AppError and client never logs tokens."""
    token = "example-core-api-token"
    password = "example-core-api-password"
    with _fake_http_server() as server:
        server.set_response(
            status=401,
            body=json.dumps(
                {"code": "not_authenticated", "message": "Authentication required.", "fields": []}
            ).encode("utf-8"),
        )
        with caplog.at_level("DEBUG"), CoreApiClient(server.url) as client:
            with pytest.raises(CoreApiError) as exc_info:
                client.request("POST", "/api/test", access_token=token, json={"password": password})
            assert isinstance(exc_info.value, AppError)
            assert exc_info.value.status_code == 401
            assert exc_info.value.code == "not_authenticated"
            assert token not in repr(client)
            assert password not in repr(client)

    assert token not in caplog.text
    assert password not in caplog.text


def test_auth_client_reaches_real_supabase_auth_health(test_auth_url: str) -> None:
    """SET-07: AuthClient reaches the real Supabase Auth container health endpoint."""
    with AuthClient(test_auth_url) as client:
        response = client.request("GET", "/health")
    assert response.status_code == 200
