import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL

from app.api.main import create_app
from app.api.settings import ApiSettings, get_api_settings
from app.db.settings import DatabaseSettings


def _get_closed_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
        return int(address[1])


@contextmanager
def _stalling_tcp_server() -> Iterator[int]:
    stop_event = threading.Event()
    accepted_sockets: list[socket.socket] = []
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    server.settimeout(0.2)
    port = int(server.getsockname()[1])

    def _serve() -> None:
        while not stop_event.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            accepted_sockets.append(conn)
            stop_event.wait(timeout=10.0)

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        stop_event.set()
        for conn in accepted_sockets:
            conn.close()
        server.close()
        thread.join(timeout=2.0)


def test_health_returns_ok_when_database_is_reachable(test_database_url: URL) -> None:
    """SET-05: GET /api/health returns 200 ok when the database answers."""
    app = create_app(settings=ApiSettings(database=DatabaseSettings(url=test_database_url)))

    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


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
    assert isinstance(body["message"], str)
    assert body["message"].strip() != ""
    assert body["fields"] == []
    for leaked in (password, "SELECT", "Traceback"):
        assert leaked not in response.text
        assert leaked not in caplog.text


def test_health_gives_up_quickly_when_database_stalls() -> None:
    """AC-SET-03, SET-05: GET /api/health fails fast instead of hanging on a stalling DB."""
    with _stalling_tcp_server() as port:
        db_url = URL.create(
            drivername="postgresql+psycopg",
            username="app",
            password="stalling-db-pass-probe",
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

        with TestClient(app) as client:
            start = time.monotonic()
            response = client.get("/api/health")
            elapsed = time.monotonic() - start

    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "service_unavailable"
    assert body["fields"] == []
    assert elapsed < 5.0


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
    """SET-04, GEN-08: API settings read env vars and redact sensitive values."""
    placeholder_key = "example-test-gemini-placeholder"
    db_password = "example-db-pass-probe"
    settings = get_api_settings(
        {
            "DATABASE_URL": f"postgresql://app:{db_password}@127.0.0.1:55432/meal_planner_test",
            "GEMINI_API_KEY": f"  {placeholder_key}  ",
            "DB_HEALTH_CHECK_TIMEOUT": "3",
        }
    )

    assert settings.database.url.host == "127.0.0.1"
    assert settings.database.url.port == 55432
    assert settings.gemini_api_key == placeholder_key
    assert settings.sample_mode is False
    assert settings.health_check_timeout_seconds == 3
    assert placeholder_key not in repr(settings)
    assert placeholder_key not in str(settings)
    assert db_password not in repr(settings)
    assert db_password not in str(settings)

    with pytest.raises(ValueError, match="DB_HEALTH_CHECK_TIMEOUT"):
        get_api_settings({"DB_HEALTH_CHECK_TIMEOUT": "0"})
