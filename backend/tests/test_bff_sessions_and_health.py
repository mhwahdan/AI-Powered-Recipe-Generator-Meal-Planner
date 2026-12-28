import base64
import dataclasses
import hashlib
import json
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta, timezone

import pytest
import redis
from fastapi.testclient import TestClient

from app.bff.main import create_app
from app.bff.sessions import (
    SESSION_KEY_PREFIX,
    SESSION_TOKEN_BYTES,
    SESSION_TTL_SECONDS,
    SessionData,
    SessionStore,
    session_key,
)
from app.bff.settings import (
    DEFAULT_API_TIMEOUT_SECONDS,
    DEFAULT_AUTH_TIMEOUT_SECONDS,
    DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
    BffSettings,
    get_bff_settings,
)
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from app.shared.schemas import User
from tests.helpers import get_closed_local_port


class _FakeRedisServer:
    """Minimal RESP TCP server that can stall PING commands and recover."""

    def __init__(self, *, mode: str = "stall") -> None:
        self.mode = mode
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._threads: list[threading.Thread] = []
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(8)
        self._server.settimeout(0.1)
        self.port = int(self._server.getsockname()[1])
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)

    @property
    def url(self) -> str:
        return f"redis://127.0.0.1:{self.port}/0"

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
                self._sockets.append(conn)
                thread = threading.Thread(
                    target=self._handle_connection,
                    args=(conn,),
                    daemon=True,
                )
                self._threads.append(thread)
            thread.start()

    def _read_resp_command(self, buf: bytearray) -> list[bytes] | None:
        if not buf:
            return None
        if buf[0:1] != b"*":
            end = buf.find(b"\r\n")
            if end == -1:
                return None
            line = bytes(buf[:end])
            del buf[: end + 2]
            return line.split()
        pos = buf.find(b"\r\n")
        if pos == -1:
            return None
        try:
            count = int(buf[1:pos])
        except ValueError:
            return None
        pos += 2
        parts: list[bytes] = []
        for _ in range(count):
            if pos >= len(buf) or buf[pos : pos + 1] != b"$":
                return None
            line_end = buf.find(b"\r\n", pos)
            if line_end == -1:
                return None
            length = int(buf[pos + 1 : line_end])
            data_start = line_end + 2
            data_end = data_start + length
            if len(buf) < data_end + 2:
                return None
            parts.append(bytes(buf[data_start:data_end]))
            pos = data_end + 2
        del buf[:pos]
        return parts

    def _handle_connection(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            while not self._stop_event.is_set():
                try:
                    data = conn.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf.extend(data)
                if self.mode == "stall":
                    # Accept the connection and read commands, then never answer until stopped.
                    self._stop_event.wait(timeout=10.0)
                    break
                while (command := self._read_resp_command(buf)) is not None:
                    name = command[0].upper() if command else b""
                    if name == b"HELLO":
                        conn.sendall(b"%1\r\n$5\r\nproto\r\n:3\r\n")
                    elif name == b"CLIENT":
                        conn.sendall(b"+OK\r\n")
                    elif name == b"PING":
                        conn.sendall(b"+PONG\r\n")
                    else:
                        conn.sendall(b"-ERR unsupported command\r\n")
        except OSError:
            pass
        finally:
            with suppress(OSError):
                conn.close()


@contextmanager
def _fake_redis_server(*, mode: str) -> Iterator[_FakeRedisServer]:
    server = _FakeRedisServer(mode=mode)
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def tracked_redis(
    test_redis_url: str,
) -> Iterator[tuple[redis.Redis, list[str]]]:
    """Provide a real Redis client that deletes only keys registered by the test."""
    client: redis.Redis = redis.Redis.from_url(
        test_redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        retry_on_timeout=False,
    )
    created_keys: list[str] = []
    try:
        yield client, created_keys
    finally:
        if created_keys:
            client.delete(*created_keys)
        client.close()


def _make_session_data(
    *,
    email: str = "sam@example.com",
    access_token: str = "example-access-token-one",
    refresh_token: str = "example-refresh-token-one",
    expires_at: datetime | None = None,
) -> SessionData:
    expiry = datetime.now(UTC) + timedelta(minutes=10) if expires_at is None else expires_at
    return SessionData(
        user=User(id=uuid.uuid4(), email=email),
        access_token=access_token,
        refresh_token=refresh_token,
        access_token_expires_at=expiry,
    )


def _make_bff_settings(
    *,
    redis_url: str,
    redis_connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
    redis_socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url="http://127.0.0.1:8000",
        auth_url="http://127.0.0.1:9999",
        redis_connect_timeout_seconds=redis_connect_timeout_seconds,
        redis_socket_timeout_seconds=redis_socket_timeout_seconds,
    )


def _assert_service_unavailable(response: object) -> None:
    from httpx2 import Response

    assert isinstance(response, Response)
    assert response.status_code == 503
    body = response.json()
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == "service_unavailable"
    assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
    assert body["fields"] == []


# ---------------------------------------------------------------------------
# BFF settings (SET-04, GEN-08, GEN-11)
# ---------------------------------------------------------------------------


def test_bff_settings_defaults_and_env_loading() -> None:
    """SET-04, SET-07: defaults match spec and env vars are loaded cleanly."""
    defaults = get_bff_settings({})
    assert defaults.api_timeout_seconds == 100.0
    assert defaults.api_timeout_seconds == DEFAULT_API_TIMEOUT_SECONDS
    assert defaults.auth_timeout_seconds == 10.0
    assert defaults.auth_timeout_seconds == DEFAULT_AUTH_TIMEOUT_SECONDS
    assert defaults.redis_connect_timeout_seconds == DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS
    assert defaults.redis_socket_timeout_seconds == DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS
    assert defaults.redis_connect_timeout_seconds <= 5.0
    assert defaults.redis_socket_timeout_seconds <= 5.0
    assert defaults.cookie_secure is False
    assert defaults.demo_account_enabled is True
    assert defaults.demo_password == ""

    loaded = get_bff_settings(
        {
            "REDIS_URL": "redis://localhost:56379/2",
            "API_URL": "http://localhost:8001",
            "AUTH_URL": "http://localhost:9991",
            "COOKIE_SECURE": "true",
            "DEMO_ACCOUNT_ENABLED": "false",
            "DEMO_PASSWORD": "  keep-spaces-demo-pass  ",
        }
    )
    assert loaded.redis_url == "redis://localhost:56379/2"
    assert loaded.api_url == "http://localhost:8001"
    assert loaded.auth_url == "http://localhost:9991"
    assert loaded.cookie_secure is True
    assert loaded.demo_account_enabled is False
    assert loaded.demo_password == "  keep-spaces-demo-pass  "


@pytest.mark.parametrize(
    "env",
    [
        {"COOKIE_SECURE": "maybe"},
        {"DEMO_ACCOUNT_ENABLED": "2"},
        {"REDIS_URL": "http://127.0.0.1:56379/0"},
        {"API_URL": "redis://127.0.0.1:8000"},
        {"AUTH_URL": "ftp://127.0.0.1:9999"},
        {"API_URL": "http://"},
    ],
)
def test_bff_settings_rejects_invalid_env_values(env: dict[str, str]) -> None:
    """SET-04: invalid URLs and booleans raise ValueError."""
    with pytest.raises(ValueError):
        get_bff_settings(env)


def test_bff_settings_rejects_non_positive_timeouts() -> None:
    """SET-07: timeouts must be strictly positive."""
    for field_name in (
        "api_timeout_seconds",
        "auth_timeout_seconds",
        "redis_connect_timeout_seconds",
        "redis_socket_timeout_seconds",
    ):
        kwargs: dict[str, object] = {
            "redis_url": "redis://127.0.0.1:56379/0",
            "api_url": "http://127.0.0.1:8000",
            "auth_url": "http://127.0.0.1:9999",
            field_name: 0,
        }
        with pytest.raises(ValueError, match=field_name):
            BffSettings(**kwargs)  # type: ignore[arg-type]


def test_bff_settings_has_no_db_gemini_or_signing_key_fields_and_redacts_secrets() -> None:
    """GEN-11, GEN-08: BFF has no DB/Gemini/signing-key settings and redacts secrets."""
    field_names = {f.name for f in dataclasses.fields(BffSettings)}
    forbidden_substrings = ("database", "db_", "gemini", "jwt", "signing", "private_key")
    for name in field_names:
        for forbidden in forbidden_substrings:
            assert forbidden not in name.lower(), name

    redis_password = "example-redis-pass-probe"
    demo_password = "example-demo-pass-probe"
    settings = get_bff_settings(
        {
            "REDIS_URL": f"redis://:{redis_password}@127.0.0.1:56379/0",
            "DEMO_PASSWORD": demo_password,
            "DATABASE_URL": "postgresql://app:ignored@database:5432/meal_planner",
            "GEMINI_API_KEY": "example-ignored-gemini-value",
            "APP_DB_PASSWORD": "example-ignored-app-db-pass",
            "AUTH_DB_PASSWORD": "example-ignored-auth-db-pass",
            "GOTRUE_JWT_KEYS": "example-ignored-jwk",
            "GOTRUE_JWT_SECRET": "example-ignored-jwt-secret",
        }
    )

    for rendered in (repr(settings), str(settings)):
        assert redis_password not in rendered
        assert demo_password not in rendered
        assert "example-ignored" not in rendered


# ---------------------------------------------------------------------------
# Redis session store (BFF-05, GEN-01, GEN-08)
# ---------------------------------------------------------------------------


def test_session_store_create_stores_only_hashed_token_and_7_day_ttl(
    test_redis_url: str,
    tracked_redis: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-05, GEN-01: Redis stores session under SHA-256 hash with 7-day TTL and UTC expiry."""
    raw_redis, created_keys = tracked_redis
    plus_two = timezone(timedelta(hours=2))
    local_expiry = datetime(2027, 1, 2, 12, 0, 0, tzinfo=plus_two)
    session = _make_session_data(expires_at=local_expiry)

    with SessionStore(test_redis_url) as store:
        token = store.create(session)
        expected_key = f"{SESSION_KEY_PREFIX}{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
        created_keys.append(expected_key)

        assert session_key(token) == expected_key
        raw_token_bytes = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        assert len(raw_token_bytes) >= SESSION_TOKEN_BYTES

        assert raw_redis.exists(expected_key) == 1
        assert raw_redis.exists(token) == 0
        assert raw_redis.exists(f"{SESSION_KEY_PREFIX}{token}") == 0

        stored_value = raw_redis.get(expected_key)
        assert isinstance(stored_value, str)
        assert token not in stored_value

        ttl = raw_redis.ttl(expected_key)
        assert isinstance(ttl, int)
        assert SESSION_TTL_SECONDS - 10 <= ttl <= SESSION_TTL_SECONDS

        loaded = store.get_with_raw(token)

    assert loaded is not None
    assert loaded.session.user == session.user
    assert loaded.session.access_token == session.access_token
    assert loaded.session.refresh_token == session.refresh_token
    assert loaded.session.access_token_expires_at.tzinfo == UTC
    assert loaded.session.access_token_expires_at == local_expiry.astimezone(UTC)


def test_session_store_get_and_swap_preserve_remaining_ttl(
    test_redis_url: str,
    tracked_redis: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-05: reading and updating a session never extends its fixed expiry."""
    raw_redis, created_keys = tracked_redis
    original = _make_session_data()
    updated = SessionData(
        user=original.user,
        access_token="example-access-token-rotated",
        refresh_token="example-refresh-token-rotated",
        access_token_expires_at=datetime.now(UTC) + timedelta(minutes=20),
    )

    with SessionStore(test_redis_url) as store:
        token = store.create(original)
        key = session_key(token)
        created_keys.append(key)

        # Shorten the key's TTL in Redis so we can verify updates keep it without sleeping.
        assert raw_redis.pexpire(key, 120_000) is True
        entry = store.get_with_raw(token)
        assert entry is not None

        swapped = store.compare_and_swap(token, entry.raw, updated)
        assert swapped is not None
        remaining_ms = raw_redis.pttl(key)
        assert isinstance(remaining_ms, int)
        assert 100_000 <= remaining_ms <= 120_000

        loaded = store.get_with_raw(token)

    assert loaded is not None
    assert loaded.session.user == original.user
    assert loaded.session.access_token == "example-access-token-rotated"
    assert loaded.session.refresh_token == "example-refresh-token-rotated"
    assert loaded.session.access_token_expires_at == updated.access_token_expires_at


def test_session_store_swap_never_recreates_deleted_or_expired_session(
    test_redis_url: str,
    tracked_redis: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-05: compare_and_swap returns None and leaves Redis empty if deleted or expired."""
    raw_redis, created_keys = tracked_redis
    original = _make_session_data()
    replacement = _make_session_data(
        access_token="example-access-token-replacement",
        refresh_token="example-refresh-token-replacement",
    )

    with SessionStore(test_redis_url) as store:
        deleted_token = store.create(original)
        deleted_key = session_key(deleted_token)
        created_keys.append(deleted_key)
        deleted_entry = store.get_with_raw(deleted_token)
        assert deleted_entry is not None

        assert store.delete(deleted_token) is True
        assert store.delete(deleted_token) is False
        assert store.compare_and_swap(deleted_token, deleted_entry.raw, replacement) is None
        assert raw_redis.exists(deleted_key) == 0
        assert store.get_with_raw(deleted_token) is None

        expiring_token = store.create(original)
        expiring_key = session_key(expiring_token)
        created_keys.append(expiring_key)
        expiring_entry = store.get_with_raw(expiring_token)
        assert expiring_entry is not None

        assert raw_redis.pexpire(expiring_key, 50) is True
        deadline = time.monotonic() + 0.5
        while raw_redis.exists(expiring_key) == 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert raw_redis.exists(expiring_key) == 0

        assert store.compare_and_swap(expiring_token, expiring_entry.raw, replacement) is None
        assert raw_redis.exists(expiring_key) == 0
        assert store.get_with_raw(expiring_token) is None


def test_session_store_corrupted_json_returns_none_without_leaking(
    test_redis_url: str,
    tracked_redis: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-08: corrupted session JSON returns None and logs neither token nor payload."""
    raw_redis, created_keys = tracked_redis
    fake_token = "example-corrupted-session-token"
    bad_payload = json.dumps({"broken": "example-corrupted-payload-secret"})
    key = session_key(fake_token)
    created_keys.append(key)
    raw_redis.set(key, bad_payload, ex=60)

    with caplog.at_level("DEBUG"), SessionStore(test_redis_url) as store:
        loaded = store.get_with_raw(fake_token)

    assert loaded is None
    assert fake_token not in caplog.text
    assert "example-corrupted-payload-secret" not in caplog.text


def test_session_data_and_store_never_leak_tokens_email_or_password(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-08: tokens, email and Redis password never appear in repr/str or logs."""
    redis_password = "example-redis-pass-probe"
    email = "private-user@example.com"
    access_token = "example-access-token-secret"
    refresh_token = "example-refresh-token-secret"
    session = _make_session_data(
        email=email,
        access_token=access_token,
        refresh_token=refresh_token,
    )
    store = SessionStore(f"redis://:{redis_password}@127.0.0.1:56379/0")
    try:
        rendered = "\n".join([repr(session), str(session), repr(store), str(store)])
        for secret in (redis_password, email, access_token, refresh_token):
            assert secret not in rendered
    finally:
        store.close()
    assert redis_password not in caplog.text


# ---------------------------------------------------------------------------
# BFF health (AC-SET-03, SET-05, GEN-04, GEN-08)
# ---------------------------------------------------------------------------


def test_bff_health_returns_ok_when_redis_is_reachable(test_redis_url: str) -> None:
    """SET-05: GET /bff/health returns 200 ok when Redis answers."""
    app = create_app(settings=_make_bff_settings(redis_url=test_redis_url))
    with TestClient(app) as client:
        response = client.get("/bff/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_bff_health_returns_503_quickly_when_redis_is_unreachable(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-SET-03, SET-05, GEN-04, GEN-08: unreachable Redis returns 503 quickly without leaks."""
    port = get_closed_local_port()
    redis_password = "example-unreachable-redis-pass"
    app = create_app(
        settings=_make_bff_settings(
            redis_url=f"redis://:{redis_password}@127.0.0.1:{port}/0",
            redis_connect_timeout_seconds=0.3,
            redis_socket_timeout_seconds=0.3,
        )
    )

    with caplog.at_level("DEBUG"), TestClient(app) as client:
        start = time.monotonic()
        response = client.get("/bff/health")
        elapsed = time.monotonic() - start

    _assert_service_unavailable(response)
    assert elapsed < 1.5
    for leaked in (redis_password, "Traceback"):
        assert leaked not in response.text
        assert leaked not in caplog.text


def test_bff_health_times_out_on_stalling_redis_and_recovers() -> None:
    """AC-SET-03, SET-05: stalling Redis returns 503 fast and recovers cleanly on the same app."""
    with _fake_redis_server(mode="stall") as server:
        app = create_app(
            settings=_make_bff_settings(
                redis_url=server.url,
                redis_connect_timeout_seconds=0.25,
                redis_socket_timeout_seconds=0.25,
            )
        )
        with TestClient(app) as client:
            start = time.monotonic()
            first = client.get("/bff/health")
            assert time.monotonic() - start < 1.0
            _assert_service_unavailable(first)

            server.mode = "healthy"
            recovered = client.get("/bff/health")
            assert recovered.status_code == 200
            assert recovered.json() == {"status": "ok"}

            # Exercise stall again after a healthy pooled connection has been established.
            server.mode = "stall"
            start = time.monotonic()
            stalled_again = client.get("/bff/health")
            assert time.monotonic() - start < 1.0
            _assert_service_unavailable(stalled_again)

            server.mode = "healthy"
            recovered_again = client.get("/bff/health")
            assert recovered_again.status_code == 200
            assert recovered_again.json() == {"status": "ok"}
