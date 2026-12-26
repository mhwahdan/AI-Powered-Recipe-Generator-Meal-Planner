import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import Response

from app.bff.clients import AuthClient, ClientResponse
from app.bff.sessions import SESSION_TTL_SECONDS, SessionData, SessionStore
from app.shared.errors import AppError, FieldError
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
            message="Authentication service is unavailable.",
        )

    error_code = _extract_error_code(response.data)
    if error_code in {"user_already_exists", "email_exists"}:
        return AppError(
            status_code=409,
            code="email_taken",
            message="An account with this email already exists.",
        )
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


def register_user(
    auth_client: AuthClient,
    session_store: SessionStore,
    *,
    email: str,
    password: str,
) -> tuple[User, str]:
    """Register a user via Supabase Auth (retrying 500 once) and store a new session."""
    response = auth_client.post("/signup", json={"email": email, "password": password})
    if response.status_code == 500:
        response = auth_client.post("/signup", json={"email": email, "password": password})
    if not (200 <= response.status_code < 300):
        raise translate_auth_error(response, operation="register")
    session_data = parse_auth_session(response, operation="register")
    token = session_store.create(session_data)
    return session_data.user, token


def login_user(
    auth_client: AuthClient,
    session_store: SessionStore,
    *,
    email: str,
    password: str,
) -> tuple[User, str]:
    """Sign in via Supabase Auth (never retrying) and store a new session."""
    if not is_valid_email(email):
        raise invalid_credentials_error()
    response = auth_client.post(
        "/token",
        params={"grant_type": "password"},
        json={"email": email, "password": password},
    )
    if not (200 <= response.status_code < 300):
        raise translate_auth_error(response, operation="login")
    session_data = parse_auth_session(response, operation="login")
    token = session_store.create(session_data)
    return session_data.user, token
