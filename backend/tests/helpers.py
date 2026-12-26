import json
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.api.auth import JWT_AUDIENCE, JWT_ISSUER


def get_closed_local_port() -> int:
    """Bind an ephemeral localhost port and release it so connections are refused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def valid_claims(
    *,
    sub: Any = None,
    email: Any = "alice@example.com",
    iss: Any = JWT_ISSUER,
    aud: Any = JWT_AUDIENCE,
    exp: Any = None,
    nbf: Any = None,
) -> dict[str, Any]:
    """Build valid JWT claims matching the core API verifier requirements."""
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


class FakeJwksServer:
    """Minimal HTTP stand-in for Supabase Auth's /.well-known/jwks.json endpoint."""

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
def fake_jwks_server(keys: list[dict[str, Any]]) -> Iterator[FakeJwksServer]:
    """Start a temporary FakeJwksServer and stop it when exiting the context."""
    server = FakeJwksServer(keys)
    server.start()
    try:
        yield server
    finally:
        server.stop()
