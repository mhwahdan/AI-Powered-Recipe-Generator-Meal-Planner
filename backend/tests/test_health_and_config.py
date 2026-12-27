import os
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from app.api.main import app as default_app
from app.api.main import create_app
from app.api.settings import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS,
    DEFAULT_JWKS_TIMEOUT_SECONDS,
    ApiSettings,
    get_api_settings,
)
from app.db.settings import DatabaseSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.helpers import get_closed_local_port as _get_closed_local_port


def _pg_msg(tag: bytes, body: bytes) -> bytes:
    return tag + struct.pack("!I", 4 + len(body)) + body


class _FakePostgresServer:
    """Minimal PostgreSQL v3 wire-protocol fake supporting stall and recovery modes."""

    def __init__(self, *, mode: str) -> None:
        self.mode = mode
        self.query_received = threading.Event()
        self._lock = threading.Lock()
        self._connection_count = 0
        self._stop_event = threading.Event()
        self._sockets: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(8)
        self._server.settimeout(0.1)
        self.port = int(self._server.getsockname()[1])
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)

    @property
    def connection_count(self) -> int:
        with self._lock:
            return self._connection_count

    def start(self) -> None:
        self._accept_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            sockets = list(self._sockets)
            threads = list(self._threads)
        for sock in sockets:
            with suppress(OSError):
                sock.close()
        with suppress(OSError):
            self._server.close()
        self._accept_thread.join(timeout=2.0)
        for thread in threads:
            thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            with self._lock:
                self._connection_count += 1
                self._sockets.append(conn)
                thread = threading.Thread(
                    target=self._handle_connection,
                    args=(conn, self.mode),
                    daemon=True,
                )
                self._threads.append(thread)
            thread.start()

    def _recv_some(self, conn: socket.socket) -> bytes:
        while not self._stop_event.is_set():
            try:
                return conn.recv(4096)
            except TimeoutError:
                continue
            except OSError:
                return b""
        return b""

    def _handle_connection(self, conn: socket.socket, mode: str) -> None:
        try:
            if mode == "stall_before_login":
                self._stop_event.wait(timeout=10.0)
                return

            data = self._recv_some(conn)
            if not data:
                return
            # Handle SSLRequest (8 bytes, protocol code 80877103).
            if len(data) == 8 and struct.unpack("!II", data)[1] == 80877103:
                conn.sendall(b"N")
                data = self._recv_some(conn)
                if not data:
                    return

            conn.sendall(
                _pg_msg(b"R", struct.pack("!I", 0))
                + _pg_msg(b"S", b"server_version\x0017.0\x00")
                + _pg_msg(b"S", b"client_encoding\x00UTF8\x00")
                + _pg_msg(b"K", struct.pack("!II", 1, 2))
                + _pg_msg(b"Z", b"I")
            )

            query = self._recv_some(conn)
            if not query:
                return
            self.query_received.set()

            if mode == "stall_after_login":
                self._stop_event.wait(timeout=10.0)
                return

            row_desc = (
                struct.pack("!H", 1) + b"?column?\x00" + struct.pack("!IhIhih", 0, 0, 23, 4, -1, 0)
            )
            data_row = struct.pack("!HI", 1, 1) + b"1"
            conn.sendall(
                _pg_msg(b"T", row_desc)
                + _pg_msg(b"D", data_row)
                + _pg_msg(b"C", b"SELECT 1\x00")
                + _pg_msg(b"Z", b"I")
            )
            self._recv_some(conn)
        except OSError:
            pass
        finally:
            with suppress(OSError):
                conn.close()


@contextmanager
def _fake_postgres_server(*, mode: str) -> Iterator[_FakePostgresServer]:
    server = _FakePostgresServer(mode=mode)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def test_health_returns_ok_when_database_is_reachable(test_database_url: URL) -> None:
    """SET-05: GET /api/health returns 200 ok when the database answers."""
    app = create_app(settings=ApiSettings(database=DatabaseSettings(url=test_database_url)))

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_concurrent_calls_against_working_database_all_return_200(
    test_database_url: URL,
) -> None:
    """SET-05: concurrent /api/health calls against a healthy DB all return 200."""
    app = create_app(settings=ApiSettings(database=DatabaseSettings(url=test_database_url)))
    worker_count = 6
    barrier = threading.Barrier(worker_count)

    def _call_health() -> tuple[int, object]:
        with TestClient(app) as client:
            barrier.wait(timeout=2.0)
            response = client.get("/api/health")
            return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        results = list(pool.map(lambda _: _call_health(), range(worker_count)))

    assert results == [(200, {"status": "ok"})] * worker_count


def test_health_returns_503_when_database_is_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-SET-03, SET-05, GEN-04, GEN-08: unreachable DB returns 503 without leaks."""
    port = _get_closed_local_port()
    password = "unreachable-db-pass-probe"
    db_url = URL.create(
        drivername="postgresql+psycopg",
        username="app",
        password=password,
        host="127.0.0.1",
        port=port,
        database="meal_planner_test",
    )
    app = create_app(
        settings=ApiSettings(
            database=DatabaseSettings(url=db_url),
            health_check_timeout_seconds=1,
        )
    )

    with caplog.at_level("DEBUG"), TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "service_unavailable"
    assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
    assert body["fields"] == []
    assert "Database health check failed" in caplog.text
    for leaked in (password, "SELECT", "Traceback"):
        assert leaked not in response.text
        assert leaked not in caplog.text


def test_health_gives_up_quickly_on_stall_before_login_and_does_not_block_shutdown() -> None:
    """AC-SET-03, SET-05: stall before login returns 503 fast, coalesces, and shuts down fast."""
    with _fake_postgres_server(mode="stall_before_login") as server:
        db_url = URL.create(
            drivername="postgresql+psycopg",
            username="app",
            password="stalling-db-pass-probe",
            host="127.0.0.1",
            port=server.port,
            database="meal_planner_test",
        )
        app = create_app(
            settings=ApiSettings(
                database=DatabaseSettings(url=db_url),
                health_check_timeout_seconds=0.25,
            )
        )

        with TestClient(app) as client:
            start = time.monotonic()
            first = client.get("/api/health")
            first_elapsed = time.monotonic() - start

            assert first.status_code == 503
            first_body = first.json()
            assert set(first_body.keys()) == {"code", "message", "fields"}
            assert first_body["code"] == "service_unavailable"
            assert first_body["message"] == SERVICE_UNAVAILABLE_MESSAGE
            assert first_body["fields"] == []
            assert first_elapsed < 1.0

            followup_start = time.monotonic()
            followups = [client.get("/api/health") for _ in range(3)]
            followup_elapsed = time.monotonic() - followup_start

            assert followup_elapsed < 0.5
            for response in followups:
                assert response.status_code == 503
                assert response.json()["code"] == "service_unavailable"
                assert response.json()["message"] == SERVICE_UNAVAILABLE_MESSAGE
                assert response.json()["fields"] == []

            assert server.connection_count == 1
            shutdown_start = time.monotonic()

        shutdown_elapsed = time.monotonic() - shutdown_start
        assert shutdown_elapsed < 0.5
        probe_threads = [t for t in threading.enumerate() if t.name == "db-health-probe"]
        for thread in probe_threads:
            assert thread.daemon is True


def test_health_stall_after_login_coalesces_repeated_calls_and_recovers() -> None:
    """AC-SET-03, SET-05: stall after login returns 503 fast, coalesces, and recovers."""
    with _fake_postgres_server(mode="stall_after_login") as server:
        db_url = URL.create(
            drivername="postgresql+psycopg",
            username="app",
            password="stalling-after-login-probe",
            host="127.0.0.1",
            port=server.port,
            database="meal_planner_test",
        )
        app = create_app(
            settings=ApiSettings(
                database=DatabaseSettings(url=db_url),
                health_check_timeout_seconds=0.35,
            )
        )

        worker_count = 4
        barrier = threading.Barrier(worker_count)

        def _call_health() -> tuple[int, dict[str, object]]:
            with TestClient(app) as client:
                barrier.wait(timeout=2.0)
                response = client.get("/api/health")
                return response.status_code, response.json()

        with TestClient(app) as client:
            start = time.monotonic()
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                results = list(pool.map(lambda _: _call_health(), range(worker_count)))
            elapsed = time.monotonic() - start

            assert elapsed < 1.5
            assert server.query_received.is_set() is True
            assert server.connection_count == 1
            for status_code, body in results:
                assert status_code == 503
                assert set(body.keys()) == {"code", "message", "fields"}
                assert body["code"] == "service_unavailable"
                assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
                assert body["fields"] == []

            server.mode = "healthy"
            deadline = time.monotonic() + 2.0
            recovered = client.get("/api/health")
            while recovered.status_code != 200 and time.monotonic() < deadline:
                time.sleep(0.05)
                recovered = client.get("/api/health")
            assert recovered.status_code == 200
            assert recovered.json() == {"status": "ok"}


@pytest.mark.parametrize("env", [{}, {"GEMINI_API_KEY": "   "}])
def test_config_without_gemini_key_returns_sample_mode_true(env: dict[str, str]) -> None:
    """AC-SET-04, SET-06: sample_mode is true when GEMINI_API_KEY is unset or blank."""
    settings = get_api_settings(env)
    app = create_app(settings=settings)

    with TestClient(app) as client:
        response = client.get("/api/config")

    assert response.status_code == 200
    assert response.json() == {"sample_mode": True}


def test_config_with_gemini_key_returns_sample_mode_false_without_leaking_key() -> None:
    """AC-SET-04, SET-06, GEN-08: sample_mode is false and key is never returned."""
    placeholder_key = "example-test-gemini-placeholder"
    settings = get_api_settings({"GEMINI_API_KEY": placeholder_key})
    app = create_app(settings=settings)

    with TestClient(app) as client:
        response = client.get("/api/config")

    assert response.status_code == 200
    assert response.json() == {"sample_mode": False}
    assert placeholder_key not in response.text
    for header_value in response.headers.values():
        assert placeholder_key not in header_value


def test_api_settings_loads_env_and_redacts_secrets() -> None:
    """SET-04, GEN-08: API settings read env vars, ignore DB_HEALTH_CHECK_TIMEOUT, and redact."""
    placeholder_key = "example-test-gemini-placeholder"
    db_password = "example-db-pass-probe"
    settings = get_api_settings(
        {
            "DATABASE_URL": f"postgresql://app:{db_password}@127.0.0.1:55432/meal_planner_test",
            "GEMINI_API_KEY": f"  {placeholder_key}  ",
            "DB_HEALTH_CHECK_TIMEOUT": "x",
        }
    )

    assert settings.database.url.host == "127.0.0.1"
    assert settings.database.url.port == 55432
    assert settings.gemini_api_key == placeholder_key
    assert settings.sample_mode is False
    assert DEFAULT_JWKS_TIMEOUT_SECONDS == 3.0
    assert settings.jwks_timeout_seconds == DEFAULT_JWKS_TIMEOUT_SECONDS
    assert settings.health_check_timeout_seconds == DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS
    assert settings.gemini_model == DEFAULT_GEMINI_MODEL
    assert placeholder_key not in repr(settings)
    assert placeholder_key not in str(settings)
    assert db_password not in repr(settings)
    assert db_password not in str(settings)

    assert get_api_settings({}).gemini_model == DEFAULT_GEMINI_MODEL
    assert get_api_settings({"GEMINI_MODEL": "   "}).gemini_model == DEFAULT_GEMINI_MODEL
    assert get_api_settings({"GEMINI_MODEL": "  custom-model  "}).gemini_model == "custom-model"
    assert ApiSettings(database=settings.database, gemini_model="   ").gemini_model == (
        DEFAULT_GEMINI_MODEL
    )
    assert ApiSettings(database=settings.database, gemini_api_key="   ").sample_mode is True

    ignored_settings = get_api_settings({"DB_HEALTH_CHECK_TIMEOUT": "99"})
    assert ignored_settings.health_check_timeout_seconds == DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS

    override = ApiSettings(
        database=settings.database,
        health_check_timeout_seconds=0.25,
    )
    assert override.health_check_timeout_seconds == 0.25

    with pytest.raises(ValueError, match="health_check_timeout_seconds"):
        ApiSettings(database=settings.database, health_check_timeout_seconds=0)


def test_default_app_uses_sample_mode_from_isolated_env() -> None:
    """SET-04, SET-06: test suite clears core API env vars before app import."""
    assert default_app.state.settings.sample_mode is True
    assert default_app.state.settings.gemini_api_key == ""
    for var in (
        "DATABASE_URL",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "APP_DB_PASSWORD",
        "DB_CONNECT_TIMEOUT",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
    ):
        assert var not in os.environ


def test_pytest_ignores_polluted_host_env_and_preserves_test_database_url() -> None:
    """SET-04: polluted shell env vars do not break collection, and TEST_DATABASE_URL stays."""
    backend_dir = Path(__file__).resolve().parents[1]
    test_db_url = "postgresql+psycopg://postgres:postgres@127.0.0.1:55432/meal_planner_test"
    polluted_env = os.environ.copy()
    polluted_env.update(
        {
            "DATABASE_URL": "mysql://u:p@localhost/other",
            "DB_HOST": "broken.invalid",
            "DB_PORT": "abc",
            "DB_NAME": "other",
            "DB_USER": "other",
            "APP_DB_PASSWORD": "other-pass",
            "DB_CONNECT_TIMEOUT": "bad",
            "DB_HEALTH_CHECK_TIMEOUT": "x",
            "GEMINI_API_KEY": "example-host-gemini-placeholder",
            "GEMINI_MODEL": "polluted-model",
            "TEST_DATABASE_URL": test_db_url,
        }
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_health_and_config.py",
            "-k",
            "test_default_app_uses_sample_mode_from_isolated_env",
        ],
        cwd=backend_dir,
        env=polluted_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"

    preserve_check = subprocess.run(
        [
            sys.executable,
            "-c",
            (f"import os, tests; assert os.environ.get('TEST_DATABASE_URL') == {test_db_url!r}"),
        ],
        cwd=backend_dir,
        env=polluted_env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert preserve_check.returncode == 0, (
        f"stdout:\n{preserve_check.stdout}\nstderr:\n{preserve_check.stderr}"
    )
