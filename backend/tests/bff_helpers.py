import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.engine import URL

from app.ai.interface import RecipeGenerator
from app.api.main import create_app as create_api_app
from app.api.queue import JobQueue
from app.api.settings import ApiSettings
from app.bff.sessions import SessionData, session_key
from app.bff.settings import DEFAULT_API_TIMEOUT_SECONDS, BffSettings
from app.db.settings import DatabaseSettings

INTERNAL_HEADERS = {
    "X-Internal-Secret": "leak-should-not-appear",
    "X-Upstream-Trace": "trace-12345",
    "Server": "internal-core-api",
    "WWW-Authenticate": "Bearer",
}

StubHandler = Callable[[str, str, bytes, str | None], tuple[int, bytes, dict[str, str]]]


class CoreApiBridge:
    """Expose a real FastAPI core API app over localhost HTTP and record requests."""

    def __init__(self, app: FastAPI) -> None:
        self._client = TestClient(app, raise_server_exceptions=False)
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, auth_header))
                headers: dict[str, str] = {}
                if auth_header is not None:
                    headers["Authorization"] = auth_header
                content_type = self.headers.get("Content-Type")
                if content_type is not None:
                    headers["Content-Type"] = content_type
                response = outer._client.request(
                    self.command, self.path, content=body or None, headers=headers
                )
                resp_body = response.content
                self.send_response(response.status_code)
                if response.status_code != 204:
                    resp_ct = response.headers.get("content-type")
                    if resp_ct:
                        self.send_header("Content-Type", resp_ct)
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
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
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


class StubCoreApiServer:
    """Stub HTTP server returning configured responses with internal upstream headers."""

    def __init__(self, handler_fn: StubHandler) -> None:
        self._handler_fn = handler_fn
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stall = False
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, auth_header))
                    stall = outer._stall
                if stall:
                    outer._stop_event.wait(timeout=10.0)
                    return
                status, body, extra_headers = outer._handler_fn(
                    self.command, self.path, raw_body, auth_header
                )
                self.send_response(status)
                for key, value in extra_headers.items():
                    self.send_header(key, value)
                if status != 204:
                    self.send_header("Content-Type", "application/json")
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
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, str | None]]:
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
def core_api_bridge(
    *,
    database_url: URL,
    auth_url: str,
    db_engine: Engine | None = None,
    recipe_generator_factory: Callable[[ApiSettings], RecipeGenerator] | None = None,
    redis_url: str | None = None,
    job_queue: JobQueue | None = None,
) -> Iterator[CoreApiBridge]:
    settings_kwargs: dict[str, Any] = {
        "database": DatabaseSettings(url=database_url),
        "gemini_api_key": "",
        "auth_url": auth_url,
    }
    if redis_url is not None:
        settings_kwargs["redis_url"] = redis_url
    api_app = create_api_app(
        settings=ApiSettings(**settings_kwargs),
        recipe_generator_factory=recipe_generator_factory,
        db_engine=db_engine,
        job_queue=job_queue,
    )
    bridge = CoreApiBridge(api_app)
    bridge.start()
    try:
        yield bridge
    finally:
        bridge.stop()


@contextmanager
def stub_core_api(handler_fn: StubHandler) -> Iterator[StubCoreApiServer]:
    server = StubCoreApiServer(handler_fn)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def make_bff_settings(
    *,
    redis_url: str,
    api_url: str,
    auth_url: str,
    api_timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    cookie_secure: bool = False,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        api_timeout_seconds=api_timeout_seconds,
        cookie_secure=cookie_secure,
    )


def parse_set_cookie(header: str) -> tuple[str, str, dict[str, str | bool]]:
    parts = [part.strip() for part in header.split(";")]
    name, value = parts[0].split("=", 1)
    attrs: dict[str, str | bool] = {}
    for attr in parts[1:]:
        if "=" in attr:
            k, v = attr.split("=", 1)
            attrs[k.strip().lower()] = v.strip()
        else:
            attrs[attr.strip().lower()] = True
    return name, value, attrs


def register_session(
    client: TestClient, tokens: list[str], prefix: str = "bff"
) -> tuple[str, dict[str, str]]:
    email = f"{prefix}-{uuid.uuid4().hex}@example.com"
    res = client.post(
        "/bff/auth/register",
        json={"email": email, "password": "ValidPassword123!"},
    )
    assert res.status_code == 201, res.text
    _name, token, _attrs = parse_set_cookie(res.headers.get_list("set-cookie")[0])
    tokens.append(token)
    user = res.json()
    return token, {"id": str(user["id"]), "email": str(user["email"])}


def cookie_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"session={token}"}


def mutate_session(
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


def read_session(raw_redis: redis.Redis, token: str) -> SessionData | None:
    raw = raw_redis.get(session_key(token))
    return SessionData.from_json(raw) if isinstance(raw, str) else None


def assert_no_internal_headers(headers: Any) -> None:
    lower_headers = {k.lower() for k in headers}
    for header_name in INTERNAL_HEADERS:
        assert header_name.lower() not in lower_headers, header_name
