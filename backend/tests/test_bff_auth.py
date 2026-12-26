import hashlib
import json
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import redis
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.bff.access import require_session
from app.bff.main import create_app
from app.bff.sessions import (
    SESSION_KEY_PREFIX,
    SESSION_TTL_SECONDS,
    SessionData,
    session_key,
)
from app.bff.settings import BffSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.helpers import get_closed_local_port


class _FakeAuthServer:
    """Configurable stand-in for Supabase Auth used only to simulate failure responses."""

    def __init__(self, responses: list[tuple[int, bytes, str]] | None = None) -> None:
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._responses: list[tuple[int, bytes, str]] = list(responses or [])
        self._default_response: tuple[int, bytes, str] = (
            500,
            b'{"error_code":"unexpected_failure","msg":"default-fake-msg"}',
            "application/json",
        )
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
                        status, body, content_type = outer._default_response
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

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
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


def _valid_auth_response(
    *,
    user_id: str | None = None,
    email: str = "fake@example.com",
    access_token: str = "fake-access-token-value",
    refresh_token: str = "fake-refresh-token-value",
    expires_at: int | None = None,
    expires_in: int = 600,
) -> tuple[int, bytes, str]:
    payload: dict[str, Any] = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "user": {"id": user_id or str(uuid.uuid4()), "email": email},
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at
    else:
        payload["expires_in"] = expires_in
    return (200, json.dumps(payload).encode("utf-8"), "application/json")


def _json_response(status: int, payload: Any) -> tuple[int, bytes, str]:
    return (status, json.dumps(payload).encode("utf-8"), "application/json")


def _unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex}@example.com"


def _make_settings(
    *,
    redis_url: str,
    auth_url: str,
    cookie_secure: bool = False,
    auth_timeout_seconds: float = 10.0,
    redis_connect_timeout_seconds: float = 2.0,
    redis_socket_timeout_seconds: float = 2.0,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url="http://127.0.0.1:8000",
        auth_url=auth_url,
        cookie_secure=cookie_secure,
        auth_timeout_seconds=auth_timeout_seconds,
        redis_connect_timeout_seconds=redis_connect_timeout_seconds,
        redis_socket_timeout_seconds=redis_socket_timeout_seconds,
    )


@pytest.fixture()
def redis_cleanup(test_redis_url: str) -> Iterator[tuple[redis.Redis, list[str]]]:
    """Track Redis session keys created by a test and remove them afterwards."""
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
        keys = [session_key(token) for token in tokens if token]
        if keys:
            client.delete(*keys)
        client.close()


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
    field_name: str | None = None,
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
    assert isinstance(body["fields"], list)
    if field_name is not None:
        field_names = [entry["field"] for entry in body["fields"]]
        assert field_name in field_names, body["fields"]
    else:
        assert body["fields"] == []
    return body


def _make_app(
    *,
    test_redis_url: str,
    auth_url: str,
    cookie_secure: bool = False,
    auth_timeout_seconds: float = 10.0,
) -> FastAPI:
    return create_app(
        settings=_make_settings(
            redis_url=test_redis_url,
            auth_url=auth_url,
            cookie_secure=cookie_secure,
            auth_timeout_seconds=auth_timeout_seconds,
        )
    )


# ---------------------------------------------------------------------------
# AC-BFF-01: register creates user, session cookie (BFF-06), hashed Redis entry
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cookie_secure", [False, True])
def test_ac_bff_01_register_sets_cookie_stores_hashed_session_and_redacts_secrets(
    cookie_secure: bool,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-01, BFF-02, BFF-05, BFF-06, BFF-07, GEN-08."""
    raw_redis, tokens = redis_cleanup
    email = _unique_email("ac-bff-01")
    password = f"SecretPass-{uuid.uuid4().hex[:8]}"

    app = _make_app(
        test_redis_url=test_redis_url,
        auth_url=test_auth_url,
        cookie_secure=cookie_secure,
    )
    with caplog.at_level("DEBUG"), TestClient(app) as client:
        response = client.post("/bff/auth/register", json={"email": email, "password": password})

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body.keys()) == {"id", "email"}
    assert str(uuid.UUID(body["id"])) == body["id"].lower()
    assert body["email"] == email

    token = _assert_session_cookie(response, secure=cookie_secure)
    tokens.append(token)

    expected_key = f"{SESSION_KEY_PREFIX}{hashlib.sha256(token.encode('utf-8')).hexdigest()}"
    assert raw_redis.exists(expected_key) == 1
    assert raw_redis.exists(token) == 0
    assert raw_redis.exists(f"{SESSION_KEY_PREFIX}{token}") == 0

    raw_entry = raw_redis.get(expected_key)
    assert isinstance(raw_entry, str)
    assert token not in raw_entry
    assert password not in raw_entry

    ttl = raw_redis.ttl(expected_key)
    assert isinstance(ttl, int)
    assert SESSION_TTL_SECONDS - 30 <= ttl <= SESSION_TTL_SECONDS

    session = SessionData.from_json(raw_entry)
    assert str(session.user.id) == body["id"]
    assert session.user.email == email
    assert session.access_token_expires_at.tzinfo == UTC

    for secret in (password, token, session.access_token, session.refresh_token):
        assert secret not in response.text
        assert secret not in caplog.text


# ---------------------------------------------------------------------------
# AC-BFF-02: email trimming and case-insensitivity on register and login
# ---------------------------------------------------------------------------


def test_ac_bff_02_email_is_trimmed_and_lowercased_on_register_and_login(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-02, BFF-01, BFF-02, BFF-03."""
    _raw_redis, tokens = redis_cleanup
    base_email = _unique_email("Sam").lower()
    mixed_email = f"  {base_email.upper()}  "
    password = "ValidPassword123!"

    app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)
    with TestClient(app) as client:
        reg = client.post("/bff/auth/register", json={"email": base_email, "password": password})
        assert reg.status_code == 201, reg.text
        user_id = reg.json()["id"]
        tokens.append(_assert_session_cookie(reg, secure=False))

        dup = client.post("/bff/auth/register", json={"email": mixed_email, "password": password})
        _assert_error(dup, status=409, code="email_taken")
        assert dup.headers.get_list("set-cookie") == []

        for login_email in (base_email, mixed_email):
            res = client.post("/bff/auth/login", json={"email": login_email, "password": password})
            assert res.status_code == 200, res.text
            assert res.json() == {"id": user_id, "email": base_email}
            tokens.append(_assert_session_cookie(res, secure=False))


# ---------------------------------------------------------------------------
# AC-BFF-03: register validation, UTF-8 72-byte limit, no trimming, no leak
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("email", "password", "expected_field"),
    [
        ("valid@example.com", "abcdefg", "password"),
        ("valid@example.com", "a" * 73, "password"),
        ("valid@example.com", "é" * 40, "password"),
        ("valid@example.com", "é" * 4, "password"),
        ("not-an-email", "ValidPass123", "email"),
        ("user@localhost", "ValidPass123", "email"),
        ("@example.com", "ValidPass123", "email"),
        ("a..b@example.com", "ValidPass123", "email"),
        ("", "ValidPass123", "email"),
        ("   ", "ValidPass123", "email"),
    ],
)
def test_ac_bff_03_register_validation_rejects_invalid_inputs_without_leaking_password(
    email: str,
    password: str,
    expected_field: str,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-03, BFF-01, GEN-08: invalid email/password returns 422 without repeating password."""
    with _fake_auth_server() as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.post(
                "/bff/auth/register",
                json={"email": email, "password": password},
            )

    _assert_error(response, status=422, code="validation_error", field_name=expected_field)
    assert auth.requests == []
    assert response.headers.get_list("set-cookie") == []
    if expected_field == "password":
        assert password not in response.text
        assert password not in caplog.text


def test_register_malformed_json_never_repeats_password(
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-08: malformed JSON with a password never repeats it in response or logs."""
    secret = "SuperSecretMalformedJsonPass!"
    with _fake_auth_server() as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.post(
                "/bff/auth/register",
                content=f'{{"email":"a@example.com","password":"{secret}"'.encode(),
                headers={"Content-Type": "application/json"},
            )

    assert response.status_code == 422
    assert secret not in response.text
    assert secret not in caplog.text
    assert auth.requests == []


@pytest.mark.parametrize(
    "password",
    [
        "abcdefgh",
        "p" * 72,
        "é" * 36,
    ],
)
def test_ac_bff_03_register_and_login_accept_boundary_passwords(
    password: str,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-03, BFF-01: 8-char, 72-byte ASCII, and 72-byte UTF-8 passwords succeed."""
    _raw_redis, tokens = redis_cleanup
    email = _unique_email("boundary")
    app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)

    with TestClient(app) as client:
        reg = client.post("/bff/auth/register", json={"email": email, "password": password})
        assert reg.status_code == 201, reg.text
        tokens.append(_assert_session_cookie(reg, secure=False))

        login = client.post("/bff/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        assert login.json() == reg.json()
        tokens.append(_assert_session_cookie(login, secure=False))


def test_password_is_never_trimmed_on_register_or_login(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-01: leading/trailing spaces in passwords are preserved."""
    _raw_redis, tokens = redis_cleanup
    email = _unique_email("spaces")
    password_with_spaces = "  pass1234  "
    app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)

    with TestClient(app) as client:
        reg = client.post(
            "/bff/auth/register",
            json={"email": email, "password": password_with_spaces},
        )
        assert reg.status_code == 201, reg.text
        tokens.append(_assert_session_cookie(reg, secure=False))

        ok = client.post(
            "/bff/auth/login",
            json={"email": email, "password": password_with_spaces},
        )
        assert ok.status_code == 200, ok.text
        tokens.append(_assert_session_cookie(ok, secure=False))

        trimmed = client.post(
            "/bff/auth/login",
            json={"email": email, "password": password_with_spaces.strip()},
        )
        _assert_error(trimmed, status=401, code="invalid_credentials")


# ---------------------------------------------------------------------------
# AC-BFF-04: wrong password, unknown email, malformed email give identical 401
# ---------------------------------------------------------------------------


def test_ac_bff_04_login_gives_identical_response_for_wrong_unknown_and_malformed(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-04, BFF-01, BFF-03."""
    _raw_redis, tokens = redis_cleanup
    email = _unique_email("ac-bff-04")
    app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)

    with TestClient(app) as client:
        reg = client.post("/bff/auth/register", json={"email": email, "password": "RightPassword1"})
        assert reg.status_code == 201
        tokens.append(_assert_session_cookie(reg, secure=False))

        wrong_pw = client.post(
            "/bff/auth/login", json={"email": email, "password": "WrongPassword"}
        )
        unknown = client.post(
            "/bff/auth/login",
            json={"email": _unique_email("missing"), "password": "WrongPassword"},
        )
        malformed = client.post(
            "/bff/auth/login",
            json={"email": "not-an-email", "password": "WrongPassword"},
        )

    for res in (wrong_pw, unknown, malformed):
        _assert_error(res, status=401, code="invalid_credentials")
        assert res.headers.get_list("set-cookie") == []
    assert wrong_pw.json() == unknown.json() == malformed.json()

    with _fake_auth_server() as auth:
        fake_app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(fake_app) as client:
            res = client.post(
                "/bff/auth/login",
                json={"email": "not-an-email", "password": "SomePassword"},
            )
    _assert_error(res, status=401, code="invalid_credentials")
    assert res.json() == wrong_pw.json()
    assert auth.requests == []


# ---------------------------------------------------------------------------
# AC-BFF-05: concurrent registration and single retry on signup 500
# ---------------------------------------------------------------------------


def test_ac_bff_05_concurrent_registrations_yield_one_201_and_one_409(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-05, BFF-02."""
    raw_redis, tokens = redis_cleanup
    email = _unique_email("race")
    password = "RacePassword123!"
    app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)
    barrier = threading.Barrier(2)

    with TestClient(app) as client:

        def _attempt(_idx: int) -> Any:
            barrier.wait(timeout=5.0)
            return client.post("/bff/auth/register", json={"email": email, "password": password})

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(_attempt, range(2)))

    by_status = sorted(responses, key=lambda r: r.status_code)
    assert [r.status_code for r in by_status] == [201, 409]
    token = _assert_session_cookie(by_status[0], secure=False)
    tokens.append(token)
    assert raw_redis.exists(session_key(token)) == 1
    _assert_error(by_status[1], status=409, code="email_taken")
    assert by_status[1].headers.get_list("set-cookie") == []


def test_signup_500_is_retried_exactly_once_and_nothing_else_is_retried(
    test_redis_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-02: only signup 500 is retried once."""
    _raw_redis, tokens = redis_cleanup

    with _fake_auth_server(
        [
            _json_response(500, {"error_code": "unexpected_failure", "msg": "race"}),
            _json_response(422, {"error_code": "user_already_exists", "msg": "dup"}),
        ]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(app) as client:
            res = client.post(
                "/bff/auth/register", json={"email": "a@example.com", "password": "Password123"}
            )
    _assert_error(res, status=409, code="email_taken")
    assert len(auth.requests) == 2

    with _fake_auth_server(
        [
            _json_response(500, {"error_code": "unexpected_failure", "msg": "blip"}),
            _valid_auth_response(email="a@example.com"),
        ]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(app) as client:
            res = client.post(
                "/bff/auth/register", json={"email": "a@example.com", "password": "Password123"}
            )
    assert res.status_code == 201
    tokens.append(_assert_session_cookie(res, secure=False))
    assert len(auth.requests) == 2

    with _fake_auth_server(
        [
            _json_response(500, {"error_code": "unexpected_failure", "msg": "fail1"}),
            _json_response(500, {"error_code": "unexpected_failure", "msg": "fail2"}),
            _valid_auth_response(email="a@example.com"),
        ]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(app) as client:
            res = client.post(
                "/bff/auth/register", json={"email": "a@example.com", "password": "Password123"}
            )
    _assert_error(res, status=503, code="service_unavailable")
    assert len(auth.requests) == 2

    with _fake_auth_server(
        [
            _json_response(502, {"error_code": "bad_gateway", "msg": "down"}),
            _valid_auth_response(email="a@example.com"),
        ]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(app) as client:
            res = client.post(
                "/bff/auth/register", json={"email": "a@example.com", "password": "Password123"}
            )
    _assert_error(res, status=503, code="service_unavailable")
    assert len(auth.requests) == 1

    with _fake_auth_server(
        [
            _json_response(500, {"error_code": "unexpected_failure", "msg": "login-500"}),
            _valid_auth_response(email="a@example.com"),
        ]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(app) as client:
            res = client.post(
                "/bff/auth/login", json={"email": "a@example.com", "password": "Password123"}
            )
    _assert_error(res, status=503, code="service_unavailable")
    assert len(auth.requests) == 1


# ---------------------------------------------------------------------------
# AC-BFF-06: BFF-04 error translation table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "auth_status", "auth_code", "expected_status", "expected_code", "expected_field"),
    [
        ("/bff/auth/register", 422, "user_already_exists", 409, "email_taken", None),
        ("/bff/auth/register", 422, "email_exists", 409, "email_taken", None),
        ("/bff/auth/login", 400, "invalid_credentials", 401, "invalid_credentials", None),
        ("/bff/auth/register", 422, "weak_password", 422, "validation_error", "password"),
        ("/bff/auth/register", 400, "validation_failed", 422, "validation_error", "email"),
        ("/bff/auth/login", 400, "validation_failed", 500, "internal_error", None),
        ("/bff/auth/login", 500, "unexpected_failure", 503, "service_unavailable", None),
        ("/bff/auth/login", 502, "bad_gateway", 503, "service_unavailable", None),
        ("/bff/auth/register", 503, "overloaded", 503, "service_unavailable", None),
    ],
)
def test_ac_bff_06_auth_error_translation_table(
    path: str,
    auth_status: int,
    auth_code: str,
    expected_status: int,
    expected_code: str,
    expected_field: str | None,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-06, BFF-04, GEN-08: maps error_code and never forwards auth's message."""
    upstream_msg = "secret-upstream-auth-message-xyz"
    responses = [
        _json_response(auth_status, {"error_code": auth_code, "msg": upstream_msg}),
        _json_response(auth_status, {"error_code": auth_code, "msg": upstream_msg}),
    ]
    with _fake_auth_server(responses) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.post(
                path,
                json={"email": "sam@example.com", "password": "Password123"},
            )

    _assert_error(
        response,
        status=expected_status,
        code=expected_code,
        field_name=expected_field,
    )
    assert response.headers.get_list("set-cookie") == []
    assert upstream_msg not in response.text
    assert upstream_msg not in caplog.text


def test_ac_bff_06_unknown_auth_error_logs_only_code(
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-BFF-06, BFF-04, GEN-08: unknown error returns 500 and logs only error_code."""
    upstream_msg = "never-log-this-upstream-msg"
    with _fake_auth_server(
        [_json_response(400, {"error_code": "mystery_auth_err", "msg": upstream_msg})]
    ) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.post(
                "/bff/auth/login",
                json={"email": "sam@example.com", "password": "Password123"},
            )

    _assert_error(response, status=500, code="internal_error")
    assert "mystery_auth_err" in caplog.text
    assert upstream_msg not in caplog.text
    assert upstream_msg not in response.text


def test_ac_bff_06_unreachable_and_stalling_auth_return_503(
    test_redis_url: str,
) -> None:
    """AC-BFF-06, BFF-04, GEN-13: no answer or timeout returns 503."""
    closed_port = get_closed_local_port()
    down_app = _make_app(
        test_redis_url=test_redis_url,
        auth_url=f"http://127.0.0.1:{closed_port}",
        auth_timeout_seconds=0.25,
    )
    with TestClient(down_app) as client:
        start = time.monotonic()
        res = client.post(
            "/bff/auth/login",
            json={"email": "sam@example.com", "password": "Password123"},
        )
        assert time.monotonic() - start < 1.0
    _assert_error(res, status=503, code="service_unavailable")

    with _fake_auth_server() as auth:
        auth.set_stall(True)
        stall_app = _make_app(
            test_redis_url=test_redis_url,
            auth_url=auth.url,
            auth_timeout_seconds=0.25,
        )
        with TestClient(stall_app) as client:
            start = time.monotonic()
            res = client.post(
                "/bff/auth/login",
                json={"email": "sam@example.com", "password": "Password123"},
            )
            assert time.monotonic() - start < 1.0
    _assert_error(res, status=503, code="service_unavailable")


# ---------------------------------------------------------------------------
# Unusable success body from auth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"sentinel-secret-html-body", "text/html"),
        (b"", "application/json"),
        (b'["not-an-object"]', "application/json"),
        (
            json.dumps(
                {
                    "refresh_token": "sentinel-refresh",
                    "expires_in": 600,
                    "user": {"id": str(uuid.uuid4()), "email": "a@example.com"},
                }
            ).encode(),
            "application/json",
        ),
        (
            json.dumps(
                {
                    "access_token": "sentinel-access",
                    "expires_in": 600,
                    "user": {"id": str(uuid.uuid4()), "email": "a@example.com"},
                }
            ).encode(),
            "application/json",
        ),
        (
            json.dumps(
                {
                    "access_token": "sentinel-access",
                    "refresh_token": "sentinel-refresh",
                    "expires_in": 600,
                }
            ).encode(),
            "application/json",
        ),
        (
            json.dumps(
                {
                    "access_token": "sentinel-access",
                    "refresh_token": "sentinel-refresh",
                    "expires_in": 600,
                    "user": {"id": "not-a-uuid", "email": "a@example.com"},
                }
            ).encode(),
            "application/json",
        ),
        (
            json.dumps(
                {
                    "access_token": "sentinel-access",
                    "refresh_token": "sentinel-refresh",
                    "user": {"id": str(uuid.uuid4()), "email": "a@example.com"},
                }
            ).encode(),
            "application/json",
        ),
    ],
)
def test_unusable_auth_success_body_returns_clean_error_without_session_or_leak(
    body: bytes,
    content_type: str,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-04, GEN-08: unusable 200 body from auth gives 500 without cookie or leak."""
    with _fake_auth_server([(200, body, content_type)]) as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with caplog.at_level("DEBUG"), TestClient(app) as client:
            response = client.post(
                "/bff/auth/login",
                json={"email": "a@example.com", "password": "Password123"},
            )

    _assert_error(response, status=500, code="internal_error")
    assert response.headers.get_list("set-cookie") == []
    for sentinel in ("sentinel-secret-html-body", "sentinel-access", "sentinel-refresh"):
        assert sentinel not in response.text
        assert sentinel not in caplog.text


# ---------------------------------------------------------------------------
# SessionStoreError single exception handler (Redis down)
# ---------------------------------------------------------------------------


def test_session_store_error_returns_503_on_login_and_register_when_redis_is_down(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GEN-04, GEN-08, GEN-13: SessionStoreError returns 503 via one app handler."""
    _raw_redis, tokens = redis_cleanup
    email = _unique_email("redis-down")
    password = "RedisDownPassword123!"

    healthy_app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)
    with TestClient(healthy_app) as client:
        reg = client.post("/bff/auth/register", json={"email": email, "password": password})
        assert reg.status_code == 201
        tokens.append(_assert_session_cookie(reg, secure=False))

    closed_port = get_closed_local_port()
    down_app = create_app(
        settings=_make_settings(
            redis_url=f"redis://127.0.0.1:{closed_port}/0",
            auth_url=test_auth_url,
            redis_connect_timeout_seconds=0.25,
            redis_socket_timeout_seconds=0.25,
        )
    )
    with caplog.at_level("DEBUG"), TestClient(down_app) as client:
        login_res = client.post("/bff/auth/login", json={"email": email, "password": password})
        reg_res = client.post(
            "/bff/auth/register",
            json={"email": _unique_email("redis-down-reg"), "password": password},
        )
        health_res = client.get("/bff/health")

    for res in (login_res, reg_res, health_res):
        _assert_error(res, status=503, code="service_unavailable")
        assert res.headers.get_list("set-cookie") == []
        assert password not in res.text
    assert password not in caplog.text


# ---------------------------------------------------------------------------
# AC-BFF-12: Origin check (BFF-11)
# ---------------------------------------------------------------------------


def test_ac_bff_12_origin_check_blocks_mismatched_and_allows_matching_or_missing(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-BFF-12, BFF-11."""
    _raw_redis, tokens = redis_cleanup
    email = _unique_email("origin")
    password = "OriginPassword123!"

    with _fake_auth_server() as auth:
        fake_app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        with TestClient(fake_app, base_url="http://app.example:8080") as client:
            blocked = client.post(
                "/bff/auth/login",
                json={"email": email, "password": password},
                headers={"Origin": "http://evil.example"},
            )
            _assert_error(blocked, status=403, code="origin_mismatch")
            assert blocked.headers.get_list("set-cookie") == []

            # Invalid JSON body + bad Origin still gives 403 before reading/validating body.
            bad_json = client.post(
                "/bff/auth/login",
                content=b"{not-json",
                headers={"Content-Type": "application/json", "Origin": "http://evil.example"},
            )
            _assert_error(bad_json, status=403, code="origin_mismatch")
    assert auth.requests == []

    real_app = _make_app(test_redis_url=test_redis_url, auth_url=test_auth_url)
    with TestClient(real_app, base_url="http://app.example:8080") as client:
        reg = client.post("/bff/auth/register", json={"email": email, "password": password})
        assert reg.status_code == 201
        tokens.append(_assert_session_cookie(reg, secure=False))

        matching = client.post(
            "/bff/auth/login",
            json={"email": email, "password": password},
            headers={"Origin": "http://app.example:8080"},
        )
        assert matching.status_code == 200
        tokens.append(_assert_session_cookie(matching, secure=False))

        no_origin = client.post(
            "/bff/auth/login",
            json={"email": email, "password": password},
        )
        assert no_origin.status_code == 200
        tokens.append(_assert_session_cookie(no_origin, secure=False))


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_origin_check_covers_all_mutating_methods_before_handler(
    method: str,
    test_redis_url: str,
) -> None:
    """BFF-11: POST, PUT, PATCH, DELETE under /bff check Origin before body/handler."""
    called = False
    with _fake_auth_server() as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        app.dependency_overrides[require_session] = lambda: None

        @app.api_route("/bff/__test-origin", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
        async def handler(request: Request) -> dict[str, bool]:
            nonlocal called
            called = True
            _ = await request.body()
            return {"ok": True}

        with TestClient(app, base_url="http://example.com") as client:
            blocked = client.request(
                method,
                "/bff/__test-origin",
                headers={"Origin": "http://evil.example"},
            )
            _assert_error(blocked, status=403, code="origin_mismatch")
            assert called is False

            get_res = client.get(
                "/bff/__test-origin",
                headers={"Origin": "http://evil.example"},
            )
            assert get_res.status_code == 200
            assert called is True


@pytest.mark.parametrize(
    ("origin", "host", "expected_status"),
    [
        # Default port normalization
        ("http://example.com", "example.com:80", 200),
        ("http://example.com", "example.com", 200),
        ("http://example.com:80", "example.com", 200),
        ("https://example.com", "example.com:443", 200),
        ("https://example.com", "example.com", 200),
        ("https://example.com:443", "example.com", 200),
        ("HTTP://EXAMPLE.COM:80", "example.com", 200),
        ("http://[::1]", "[::1]:80", 200),
        ("http://[::1]:8080", "[::1]:8080", 200),
        # Mismatched ports/hosts
        ("http://example.com", "example.com:443", 403),
        ("https://example.com", "example.com:80", 403),
        ("http://example.com:8080", "example.com:9090", 403),
        ("http://[::1]:8080", "[::1]:9090", 403),
        # Null and malformed Origin values
        ("null", "example.com", 403),
        ("", "example.com", 403),
        ("not-a-url", "example.com", 403),
        ("http://example.com/path", "example.com", 403),
        ("http://example.com?q=1", "example.com", 403),
        ("http://example.com#frag", "example.com", 403),
        ("http://user@example.com", "example.com", 403),
        ("http://example.com:", "example.com", 403),
        ("http://example.com:0", "example.com", 403),
        ("http://example.com:99999", "example.com", 403),
        ("ftp://example.com", "example.com", 403),
    ],
)
def test_origin_check_default_ports_and_malformed_values(
    origin: str,
    host: str,
    expected_status: int,
    test_redis_url: str,
) -> None:
    """BFF-11: default ports match and null/malformed origins are refused."""
    with _fake_auth_server() as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        app.dependency_overrides[require_session] = lambda: None

        @app.post("/bff/__test-origin-port")
        def handler() -> dict[str, bool]:
            return {"ok": True}

        with TestClient(app) as client:
            response = client.post(
                "/bff/__test-origin-port",
                headers=[("Origin", origin), ("Host", host)],
            )

    if expected_status == 200:
        assert response.status_code == 200
    else:
        _assert_error(response, status=403, code="origin_mismatch")


def test_origin_check_refuses_duplicate_origin_headers(test_redis_url: str) -> None:
    """BFF-11: duplicate Origin headers are refused."""
    with _fake_auth_server() as auth:
        app = _make_app(test_redis_url=test_redis_url, auth_url=auth.url)
        app.dependency_overrides[require_session] = lambda: None

        @app.post("/bff/__test-origin-dup")
        def handler() -> dict[str, bool]:
            return {"ok": True}

        with TestClient(app) as client:
            response = client.post(
                "/bff/__test-origin-dup",
                headers=[
                    ("Host", "example.com"),
                    ("Origin", "http://example.com"),
                    ("Origin", "http://evil.example"),
                ],
            )
    _assert_error(response, status=403, code="origin_mismatch")
