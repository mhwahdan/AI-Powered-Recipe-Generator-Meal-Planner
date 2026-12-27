import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from app.api.settings import ApiSettings
from app.shared.errors import AppError
from app.shared.schemas import DEMO_EMAIL, User

logger = logging.getLogger(__name__)

DAILY_LIMIT_KEY_PREFIX = "gen_limit:"
DAILY_LIMIT_EXPIRY_BUFFER_SECONDS = 60
DAILY_LIMIT_REACHED_MESSAGE = (
    "You have reached today's generation limit. You can generate again after 00:00 UTC."
)

_CONSUME_LUA = """
local current = tonumber(redis.call("GET", KEYS[1])) or 0
local limit = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
if current >= limit then
    return 0
end
local updated = redis.call("INCR", KEYS[1])
if redis.call("TTL", KEYS[1]) < 0 then
    redis.call("EXPIRE", KEYS[1], ttl)
end
return updated
"""

_REFUND_LUA = """
local current = tonumber(redis.call("GET", KEYS[1]))
if not current then
    return 0
end
if current <= 0 then
    redis.call("DEL", KEYS[1])
    return 0
end
local updated = redis.call("DECR", KEYS[1])
if updated <= 0 then
    redis.call("DEL", KEYS[1])
    return 0
end
return updated
"""


class RedisUnavailableError(Exception):
    """Raised when the cache or daily-limit Redis operation cannot complete."""

    def __init__(self, cause_name: str) -> None:
        super().__init__(cause_name)
        self.cause_name = cause_name


class DailyLimitReachedError(Exception):
    """Raised when a user has exhausted their daily generation quota."""


def create_guard_redis_client(
    redis_url: str,
    *,
    connect_timeout_seconds: float,
    socket_timeout_seconds: float,
) -> redis.Redis:
    """Create a short-timeout Redis client with retries disabled for cache and limit guards."""
    return redis.Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=connect_timeout_seconds,
        socket_timeout=socket_timeout_seconds,
        retry=Retry(NoBackoff(), 0),
        retry_on_timeout=False,
    )


def is_demo_user(user: User) -> bool:
    """Identify the demo account from the verified access token email."""
    return user.email.strip().lower() == DEMO_EMAIL


def limit_for_user(user: User, settings: ApiSettings) -> int:
    """Return the configured daily generation limit for the authenticated user."""
    if is_demo_user(user):
        return settings.demo_daily_generation_limit
    return settings.daily_generation_limit


def daily_limit_error() -> AppError:
    """Return the standard 429 Error response for daily_limit_reached."""
    return AppError(
        status_code=429,
        code="daily_limit_reached",
        message=DAILY_LIMIT_REACHED_MESSAGE,
    )


def daily_limit_key(user_id: UUID, now_utc: datetime) -> str:
    """Build the Redis counter key scoped to user ID and UTC calendar day."""
    day = now_utc.astimezone(UTC).strftime("%Y-%m-%d")
    return f"{DAILY_LIMIT_KEY_PREFIX}{user_id}:{day}"


def seconds_until_key_expiry(now_utc: datetime) -> int:
    """Return seconds until next 00:00 UTC plus a short buffer so the key expires on its own."""
    current = now_utc.astimezone(UTC)
    next_midnight = datetime(current.year, current.month, current.day, tzinfo=UTC) + timedelta(
        days=1
    )
    remaining = int((next_midnight - current).total_seconds())
    return max(1, remaining) + DAILY_LIMIT_EXPIRY_BUFFER_SECONDS


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DailyLimitStore:
    """Tracks per-user daily generation units in Redis using atomic Lua scripts (SAVE-03..05)."""

    def __init__(
        self,
        client: redis.Redis,
        *,
        utc_now: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self._utc_now: Callable[[], datetime] = _utc_now if utc_now is None else utc_now
        self._consume_script: Any = client.register_script(_CONSUME_LUA)
        self._refund_script: Any = client.register_script(_REFUND_LUA)

    def consume(self, user_id: UUID, *, limit: int) -> tuple[bool, str]:
        """Atomically check, increment, and set expiry; returns (allowed, key)."""
        now_utc = self._utc_now().astimezone(UTC)
        key = daily_limit_key(user_id, now_utc)
        ttl_seconds = seconds_until_key_expiry(now_utc)
        try:
            result = self._consume_script(keys=[key], args=[str(limit), str(ttl_seconds)])
        except (RedisError, OSError) as exc:
            raise RedisUnavailableError(type(exc).__name__) from None
        return int(result) > 0, key

    def refund_key(self, key: str) -> None:
        """Atomically give back one unit for a job that never started, never below zero."""
        try:
            self._refund_script(keys=[key], args=[])
        except (RedisError, OSError) as exc:
            logger.warning(
                "Could not refund daily generation limit in Redis (%s)",
                type(exc).__name__,
            )
