import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import Request, Response

from app.bff.clients import AuthClient, ClientResponse
from app.bff.sessions import (
    REFRESH_LOCK_POLL_INTERVAL_SECONDS,
    SESSION_TTL_SECONDS,
    SessionData,
    SessionEntry,
    SessionStore,
    SessionStoreError,
)
from app.bff.settings import BffSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError, FieldError
from app.shared.schemas import DEMO_EMAIL as DEMO_EMAIL
from app.shared.schemas import User

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "session"
SESSION_COOKIE_PATH = "/bff"
EMAIL_MAX_LENGTH = 254
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_BYTES = 72

_LOCAL_PART_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE = re.compile(r"^[a-z]{2,}$")

AuthOperation = Literal["register", "login", "refresh"]


def normalize_email(email: str) -> str:
    """Trim surrounding whitespace and lowercase an email address."""
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    """Validate a normalized email address without extra dependencies."""
    if not email or len(email) > EMAIL_MAX_LENGTH:
        return False
    if not email.isascii() or any(ch.isspace() for ch in email):
        return False
    parts = email.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    if (
        not (1 <= len(local) <= 64)
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or not _LOCAL_PART_RE.fullmatch(local)
    ):
        return False
    if not (1 <= len(domain) <= 253):
        return False
    labels = domain.split(".")
    if len(labels) < 2:
        return False
    if not all(_DOMAIN_LABEL_RE.fullmatch(label) for label in labels):
        return False
    return _TLD_RE.fullmatch(labels[-1]) is not None


def set_session_cookie(response: Response, token: str, *, secure: bool) -> None:
    """Attach the browser session cookie using the BFF-06 attributes."""
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def clear_session_cookie(response: Response, *, secure: bool) -> None:
    """Clear the browser session cookie using the same name, path, and attributes."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


def build_clear_session_cookie_header(*, secure: bool) -> str:
    """Build a Set-Cookie header that clears the session cookie identically everywhere."""
    temp = Response()
    clear_session_cookie(temp, secure=secure)
    return temp.headers["set-cookie"]


class DemoAuthError(AppError):
    """Demo sign-in failure carrying a safe single-line reason for CLI stderr."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        reason: str,
    ) -> None:
        super().__init__(status_code=status_code, code=code, message=message)
        self.reason = reason


def email_taken_error() -> AppError:
    """Return the shared 409 error for an already-registered or reserved email."""
    return AppError(
        status_code=409,
        code="email_taken",
        message="An account with this email already exists.",
    )


def invalid_credentials_error() -> AppError:
    """Return the shared 401 error for invalid email or password."""
    return AppError(
        status_code=401,
        code="invalid_credentials",
        message="Invalid email or password.",
    )


def _extract_error_code(data: object) -> str | None:
    if isinstance(data, dict):
        raw_code = data.get("error_code")
        if isinstance(raw_code, str) and raw_code.strip():
            return raw_code.strip()
    return None


def translate_auth_error(response: ClientResponse, *, operation: AuthOperation) -> AppError:
    """Translate Supabase Auth error responses per BFF-04 without forwarding its messages."""
    if response.status_code >= 500:
        logger.warning(
            "Auth %s failed with status %s",
            operation,
            response.status_code,
        )
        return AppError(
            status_code=503,
            code="service_unavailable",
            message=SERVICE_UNAVAILABLE_MESSAGE,
        )

    error_code = _extract_error_code(response.data)
    if error_code in {"user_already_exists", "email_exists"}:
        return email_taken_error()
    if error_code == "invalid_credentials":
        return invalid_credentials_error()
    if error_code == "weak_password":
        return AppError(
            status_code=422,
            code="validation_error",
            message="Some fields need your attention.",
            fields=[FieldError(field="password", message="Password does not meet requirements.")],
        )
    if error_code == "validation_failed" and operation == "register":
        return AppError(
            status_code=422,
            code="validation_error",
            message="Some fields need your attention.",
            fields=[FieldError(field="email", message="Enter a valid email address.")],
        )

    logger.error(
        "Unexpected auth error on %s (status=%s, error_code=%s)",
        operation,
        response.status_code,
        error_code or "<missing>",
    )
    return AppError(
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def _unusable_auth_response(operation: AuthOperation, reason: str) -> AppError:
    logger.error("Auth %s returned unusable response (%s)", operation, reason)
    return AppError(
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def parse_auth_session(response: ClientResponse, *, operation: AuthOperation) -> SessionData:
    """Validate and extract a SessionData object from a 2xx Supabase Auth response."""
    data = response.data
    if not isinstance(data, dict):
        raise _unusable_auth_response(operation, "body_not_object")

    access_token = data.get("access_token")
    refresh_token = data.get("refresh_token")
    if not isinstance(access_token, str) or not access_token:
        raise _unusable_auth_response(operation, "missing_access_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise _unusable_auth_response(operation, "missing_refresh_token")

    expires_at: datetime | None = None
    raw_expires_at = data.get("expires_at")
    if (
        not isinstance(raw_expires_at, bool)
        and isinstance(raw_expires_at, int)
        and raw_expires_at > 0
    ):
        try:
            expires_at = datetime.fromtimestamp(raw_expires_at, tz=UTC)
        except (OverflowError, OSError, ValueError):
            raise _unusable_auth_response(operation, "invalid_expires_at") from None
    else:
        raw_expires_in = data.get("expires_in")
        if (
            not isinstance(raw_expires_in, bool)
            and isinstance(raw_expires_in, int)
            and raw_expires_in > 0
        ):
            try:
                expires_at = datetime.now(UTC) + timedelta(seconds=raw_expires_in)
            except (OverflowError, ValueError):
                raise _unusable_auth_response(operation, "invalid_expires_in") from None
    if expires_at is None:
        raise _unusable_auth_response(operation, "missing_expiry")

    raw_user = data.get("user")
    if not isinstance(raw_user, dict):
        raise _unusable_auth_response(operation, "missing_user")
    raw_id = raw_user.get("id")
    raw_email = raw_user.get("email")
    if not isinstance(raw_id, str):
        raise _unusable_auth_response(operation, "missing_user_id")
    try:
        user_id = UUID(raw_id)
    except ValueError:
        raise _unusable_auth_response(operation, "invalid_user_id") from None
    if str(user_id) != raw_id.lower():
        raise _unusable_auth_response(operation, "invalid_user_id")
    if not isinstance(raw_email, str) or not raw_email.strip():
        raise _unusable_auth_response(operation, "missing_user_email")

    return SessionData(
        user=User(id=user_id, email=raw_email),
        access_token=access_token,
        refresh_token=refresh_token,
        access_token_expires_at=expires_at,
    )


def _signup_in_auth(auth_client: AuthClient, *, email: str, password: str) -> ClientResponse:
    response = auth_client.post("/signup", json={"email": email, "password": password})
    if response.status_code == 500:
        response = auth_client.post("/signup", json={"email": email, "password": password})
    return response


def _login_in_auth(auth_client: AuthClient, *, email: str, password: str) -> ClientResponse:
    return auth_client.post(
        "/token",
        params={"grant_type": "password"},
        json={"email": email, "password": password},
    )


def register_user(
    auth_client: AuthClient,
    *,
    email: str,
    password: str,
) -> SessionData:
    """Register a user via Supabase Auth (retrying 500 once) and return session data."""
    normalized = normalize_email(email)
    if normalized == DEMO_EMAIL:
        raise email_taken_error()
    response = _signup_in_auth(auth_client, email=normalized, password=password)
    if not (200 <= response.status_code < 300):
        raise translate_auth_error(response, operation="register")
    return parse_auth_session(response, operation="register")


def login_user(
    auth_client: AuthClient,
    *,
    email: str,
    password: str,
) -> SessionData:
    """Sign in via Supabase Auth (never retrying) and return session data."""
    normalized = normalize_email(email)
    if normalized == DEMO_EMAIL or not is_valid_email(normalized):
        raise invalid_credentials_error()
    response = _login_in_auth(auth_client, email=normalized, password=password)
    if not (200 <= response.status_code < 300):
        raise translate_auth_error(response, operation="login")
    return parse_auth_session(response, operation="login")


def _validate_demo_password(demo_password: str) -> None:
    if not demo_password or not demo_password.strip():
        reason = "DEMO_PASSWORD is missing or blank."
        logger.error("Demo sign-in failed: %s", reason)
        raise DemoAuthError(
            status_code=500,
            code="internal_error",
            message="An unexpected error occurred.",
            reason=reason,
        )
    if (
        len(demo_password) < PASSWORD_MIN_LENGTH
        or len(demo_password.encode("utf-8")) > PASSWORD_MAX_BYTES
    ):
        reason = "DEMO_PASSWORD must be at least 8 characters and at most 72 bytes in UTF-8."
        logger.error("Demo sign-in failed: %s", reason)
        raise DemoAuthError(
            status_code=500,
            code="internal_error",
            message="An unexpected error occurred.",
            reason=reason,
        )


def _translate_demo_auth_error(response: ClientResponse, *, operation: AuthOperation) -> AppError:
    if response.status_code >= 500:
        logger.warning("Demo auth %s failed with status %s", operation, response.status_code)
        return AppError(
            status_code=503,
            code="service_unavailable",
            message=SERVICE_UNAVAILABLE_MESSAGE,
        )
    error_code = _extract_error_code(response.data) or "<missing>"
    logger.error(
        "Unexpected demo auth error on %s (status=%s, error_code=%s)",
        operation,
        response.status_code,
        error_code,
    )
    return DemoAuthError(
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
        reason=(
            f"Unexpected auth response on {operation} "
            f"(status={response.status_code}, error_code={error_code})."
        ),
    )


def authenticate_demo_user(
    auth_client: AuthClient,
    *,
    demo_account_enabled: bool,
    demo_password: str,
) -> SessionData:
    """Sign in as the demo user, creating the account once on first use (BFF-13)."""
    if not demo_account_enabled:
        raise DemoAuthError(
            status_code=404,
            code="demo_disabled",
            message="Demo account is disabled.",
            reason="Demo account is disabled.",
        )
    _validate_demo_password(demo_password)

    login_response = _login_in_auth(auth_client, email=DEMO_EMAIL, password=demo_password)
    if 200 <= login_response.status_code < 300:
        return parse_auth_session(login_response, operation="login")
    if not (
        400 <= login_response.status_code < 500
        and _extract_error_code(login_response.data) == "invalid_credentials"
    ):
        raise _translate_demo_auth_error(login_response, operation="login")

    signup_response = _signup_in_auth(auth_client, email=DEMO_EMAIL, password=demo_password)
    if 200 <= signup_response.status_code < 300:
        return parse_auth_session(signup_response, operation="register")
    if not (
        400 <= signup_response.status_code < 500
        and _extract_error_code(signup_response.data) in {"user_already_exists", "email_exists"}
    ):
        raise _translate_demo_auth_error(signup_response, operation="register")

    retry_login = _login_in_auth(auth_client, email=DEMO_EMAIL, password=demo_password)
    if 200 <= retry_login.status_code < 300:
        return parse_auth_session(retry_login, operation="login")
    if (
        400 <= retry_login.status_code < 500
        and _extract_error_code(retry_login.data) == "invalid_credentials"
    ):
        reason = f"Demo account {DEMO_EMAIL} exists with a different password than DEMO_PASSWORD."
        logger.error("Demo sign-in failed: %s", reason)
        raise DemoAuthError(
            status_code=500,
            code="internal_error",
            message="An unexpected error occurred.",
            reason=reason,
        )
    raise _translate_demo_auth_error(retry_login, operation="login")


def revoke_access_token_in_auth(
    auth_client: AuthClient,
    access_token: str,
) -> ClientResponse | None:
    """Call POST /logout?scope=local in Supabase Auth, returning None on transport error."""
    try:
        return auth_client.post(
            "/logout",
            params={"scope": "local"},
            access_token=access_token,
        )
    except AppError:
        return None


def _refresh_access_token_for_logout(
    auth_client: AuthClient,
    refresh_token: str,
) -> str | None:
    try:
        response = auth_client.post(
            "/token",
            params={"grant_type": "refresh_token"},
            json={"refresh_token": refresh_token},
        )
    except AppError:
        return None
    if not (200 <= response.status_code < 300):
        logger.warning("Auth refresh before logout failed with status %s", response.status_code)
        return None
    try:
        refreshed = parse_auth_session(response, operation="refresh")
    except AppError:
        return None
    return refreshed.access_token


def _revoke_in_auth(auth_client: AuthClient, session: SessionData) -> None:
    if session.access_token_expires_at <= datetime.now(UTC):
        refreshed_token = _refresh_access_token_for_logout(auth_client, session.refresh_token)
        if refreshed_token is None:
            return
        response = revoke_access_token_in_auth(auth_client, refreshed_token)
        if response is not None and not (200 <= response.status_code < 300):
            logger.warning("Auth logout failed with status %s", response.status_code)
        return

    response = revoke_access_token_in_auth(auth_client, session.access_token)
    if response is None or (200 <= response.status_code < 300):
        return
    if response.status_code in {401, 403}:
        refreshed_token = _refresh_access_token_for_logout(auth_client, session.refresh_token)
        if refreshed_token is None:
            return
        retry = revoke_access_token_in_auth(auth_client, refreshed_token)
        if retry is not None and not (200 <= retry.status_code < 300):
            logger.warning("Auth logout retry failed with status %s", retry.status_code)
        return
    logger.warning("Auth logout failed with status %s", response.status_code)


def end_session(
    *,
    session_token: str,
    session_store: SessionStore,
    auth_client: AuthClient,
    lock_ttl_seconds: float,
    lock_wait_timeout_seconds: float,
) -> None:
    """Delete a session in Redis and revoke it locally in Supabase Auth (best effort)."""
    if not session_token:
        return
    if session_store.get_with_raw(session_token) is None:
        session_store.delete(session_token)
        return

    deadline = time.monotonic() + lock_wait_timeout_seconds
    owner: str | None = None
    while owner is None:
        owner = session_store.acquire_refresh_lock(session_token, ttl_seconds=lock_ttl_seconds)
        if owner is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(REFRESH_LOCK_POLL_INTERVAL_SECONDS, remaining))

    current: SessionEntry | None = None
    try:
        current = session_store.get_with_raw(session_token)
        session_store.delete(session_token)
    finally:
        if owner is not None:
            try:
                session_store.release_refresh_lock(session_token, owner)
            except SessionStoreError as exc:
                logger.warning(
                    "Failed to release refresh lock (%s)",
                    exc.cause_name or type(exc).__name__,
                )

    if current is not None:
        _revoke_in_auth(auth_client, current.session)


def complete_sign_in(
    *,
    request: Request,
    response: Response,
    session_data: SessionData,
    session_store: SessionStore,
    auth_client: AuthClient,
    settings: BffSettings,
) -> User:
    """Save the new session, set its cookie, then end any replaced session (BFF-09)."""
    old_token = request.cookies.get(SESSION_COOKIE_NAME)
    new_token = session_store.create(session_data)
    set_session_cookie(response, new_token, secure=settings.cookie_secure)
    if old_token and old_token != new_token:
        try:
            end_session(
                session_token=old_token,
                session_store=session_store,
                auth_client=auth_client,
                lock_ttl_seconds=settings.refresh_lock_ttl_seconds,
                lock_wait_timeout_seconds=settings.refresh_lock_wait_timeout_seconds,
            )
        except SessionStoreError as exc:
            logger.warning(
                "Failed to end replaced session (%s)",
                exc.cause_name or type(exc).__name__,
            )
    return session_data.user
