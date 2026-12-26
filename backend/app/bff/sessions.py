import hashlib
import json
import logging
import math
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Self
from uuid import UUID

import redis
from redis.exceptions import RedisError

from app.bff.settings import (
    DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
    redact_url,
)
from app.shared.schemas import User

logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
SESSION_TOKEN_BYTES = 32
SESSION_KEY_PREFIX = "session:"
SESSION_LOCK_KEY_PREFIX = "session_lock:"

_CAS_SESSION_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    redis.call("SET", KEYS[1], ARGV[2], "XX", "KEEPTTL")
    return 1
end
return 0
"""

_DELETE_IF_UNCHANGED_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


class SessionStoreError(Exception):
    """Raised when Redis cannot be reached or fails during a session operation."""

    def __init__(self, message: str, *, cause_name: str | None = None) -> None:
        super().__init__(message)
        self.cause_name = cause_name


def session_key(token: str) -> str:
    """Map a session token to its Redis key using SHA-256."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"{SESSION_KEY_PREFIX}{digest}"


def session_lock_key(token: str) -> str:
    """Map a session token to its Redis refresh-lock key using SHA-256."""
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"{SESSION_LOCK_KEY_PREFIX}{digest}"


@dataclass(frozen=True)
class SessionData:
    user: User
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_token_expires_at: datetime

    def __post_init__(self) -> None:
        if not self.access_token:
            raise ValueError("access_token must not be empty.")
        if not self.refresh_token:
            raise ValueError("refresh_token must not be empty.")
        if self.access_token_expires_at.tzinfo is None:
            raise ValueError("access_token_expires_at must be timezone-aware.")
        object.__setattr__(
            self,
            "access_token_expires_at",
            self.access_token_expires_at.astimezone(UTC),
        )

    def __repr__(self) -> str:
        return (
            f"SessionData(user_id={self.user.id}, "
            f"access_token_expires_at={self.access_token_expires_at.isoformat()!r})"
        )

    def to_json(self) -> str:
        payload = {
            "user": {"id": str(self.user.id), "email": self.user.email},
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "access_token_expires_at": self.access_token_expires_at.isoformat(),
        }
        return json.dumps(payload)

    @classmethod
    def from_json(cls, raw: str) -> "SessionData":
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Session payload must be a JSON object.")
        raw_user = payload.get("user")
        if not isinstance(raw_user, dict):
            raise ValueError("Session payload is missing user object.")
        raw_id = raw_user.get("id")
        raw_email = raw_user.get("email")
        if not isinstance(raw_id, str) or not isinstance(raw_email, str):
            raise ValueError("Session user fields must be strings.")
        raw_access = payload.get("access_token")
        raw_refresh = payload.get("refresh_token")
        raw_expiry = payload.get("access_token_expires_at")
        if not isinstance(raw_access, str) or not isinstance(raw_refresh, str):
            raise ValueError("Session tokens must be strings.")
        if not isinstance(raw_expiry, str):
            raise ValueError("Session expiry must be a string.")
        return cls(
            user=User(id=UUID(raw_id), email=raw_email),
            access_token=raw_access,
            refresh_token=raw_refresh,
            access_token_expires_at=datetime.fromisoformat(raw_expiry),
        )


@dataclass(frozen=True)
class SessionEntry:
    """Session data paired with its exact serialized JSON in Redis for CAS updates."""

    session: SessionData
    raw: str = field(repr=False)

    def __repr__(self) -> str:
        return f"SessionEntry(session={self.session!r})"


class SessionStore:
    """Stores browser sessions in Redis under SHA-256 hashes with a fixed 7-day expiry."""

    def __init__(
        self,
        redis_url: str,
        *,
        connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
        socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
        ttl_seconds: int = SESSION_TTL_SECONDS,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be positive, got {ttl_seconds}.")
        self._redacted_url = redact_url(redis_url)
        self._ttl_seconds = ttl_seconds
        self._client: redis.Redis = redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=connect_timeout_seconds,
            socket_timeout=socket_timeout_seconds,
            retry_on_timeout=False,
        )
        self._cas_script = self._client.register_script(_CAS_SESSION_LUA)
        self._delete_if_eq_script = self._client.register_script(_DELETE_IF_UNCHANGED_LUA)

    def __repr__(self) -> str:
        return f"SessionStore(redis_url={self._redacted_url!r}, ttl_seconds={self._ttl_seconds!r})"

    def ping(self) -> None:
        """Verify that Redis answers quickly."""
        try:
            ok = self._client.ping()
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        if not ok:
            raise SessionStoreError("Redis ping failed.", cause_name="UnexpectedResult")

    def create(self, session: SessionData) -> str:
        """Store a new session with a fixed expiry and return its random token."""
        token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
        try:
            stored = self._client.set(
                session_key(token),
                session.to_json(),
                ex=self._ttl_seconds,
                nx=True,
            )
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        if not stored:
            raise SessionStoreError("Could not store session.", cause_name="StoreFailed")
        return token

    def get_with_raw(self, token: str) -> SessionEntry | None:
        """Read a session and its raw Redis JSON, returning None if missing or corrupted."""
        if not token:
            return None
        try:
            raw = self._client.get(session_key(token))
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        if raw is None or not isinstance(raw, str):
            return None
        try:
            return SessionEntry(session=SessionData.from_json(raw), raw=raw)
        except (TypeError, ValueError):
            logger.warning("Ignoring corrupted session entry in Redis")
            return None

    def get(self, token: str) -> SessionData | None:
        """Read a session by plain token, returning None if missing or corrupted."""
        entry = self.get_with_raw(token)
        return None if entry is None else entry.session

    def compare_and_swap(
        self,
        token: str,
        expected_raw: str,
        session: SessionData,
    ) -> SessionEntry | None:
        """Update a session only if its current Redis value still matches expected_raw."""
        if not token:
            return None
        new_raw = session.to_json()
        try:
            swapped = self._cas_script(keys=[session_key(token)], args=[expected_raw, new_raw])
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        if swapped == 1:
            return SessionEntry(session=session, raw=new_raw)
        return None

    def delete_if_unchanged(self, token: str, expected_raw: str) -> bool:
        """Delete a session only if its current Redis value still matches expected_raw."""
        if not token:
            return False
        try:
            deleted = self._delete_if_eq_script(keys=[session_key(token)], args=[expected_raw])
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        return bool(deleted == 1)

    def acquire_refresh_lock(self, token: str, *, ttl_seconds: float) -> str | None:
        """Acquire a per-session Redis lock with a bounded TTL, returning its owner token."""
        if not token:
            return None
        ttl_ms = max(1, math.ceil(ttl_seconds * 1000))
        owner = secrets.token_hex(16)
        try:
            acquired = self._client.set(
                session_lock_key(token),
                owner,
                nx=True,
                px=ttl_ms,
            )
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        return owner if acquired else None

    def release_refresh_lock(self, token: str, owner: str) -> bool:
        """Release the per-session Redis lock only if it is still held by owner."""
        if not token or not owner:
            return False
        try:
            released = self._delete_if_eq_script(keys=[session_lock_key(token)], args=[owner])
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        return bool(released == 1)

    def update(self, token: str, session: SessionData) -> bool:
        """Replace an existing session without extending its TTL or recreating deleted keys."""
        if not token:
            return False
        try:
            updated = self._client.set(
                session_key(token),
                session.to_json(),
                xx=True,
                keepttl=True,
            )
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        return bool(updated)

    def delete(self, token: str) -> bool:
        """Delete a session by plain token. Returns True if a key was removed."""
        if not token:
            return False
        try:
            deleted = self._client.delete(session_key(token))
        except (RedisError, OSError) as exc:
            raise SessionStoreError(
                "Redis is unavailable.",
                cause_name=type(exc).__name__,
            ) from None
        return bool(deleted)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()
