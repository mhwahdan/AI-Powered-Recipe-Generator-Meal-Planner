import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

DEFAULT_REDIS_URL = "redis://redis:6379/0"
DEFAULT_API_URL = "http://api:8000"
DEFAULT_AUTH_URL = "http://auth:9999"
DEFAULT_API_TIMEOUT_SECONDS = 100.0
DEFAULT_AUTH_TIMEOUT_SECONDS = 10.0
DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS = 2.0
DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS = 2.0
DEFAULT_REFRESH_LOCK_TTL_SECONDS = 12.0
DEFAULT_REFRESH_LOCK_WAIT_TIMEOUT_SECONDS = 13.0

_TRUE_VALUES = frozenset({"true", "1", "yes"})
_FALSE_VALUES = frozenset({"false", "0", "no"})
_HTTP_SCHEMES = frozenset({"http", "https"})
_REDIS_SCHEMES = frozenset({"redis", "rediss"})


def redact_url(raw_url: str) -> str:
    """Return a URL string with any embedded password replaced by '***'."""
    try:
        parts = urlsplit(raw_url)
    except ValueError:
        return "<invalid-url>"
    if parts.password is None:
        return raw_url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    userinfo = f"{parts.username}:***" if parts.username is not None else ":***"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{userinfo}@{host}:{port}" if port is not None else f"{userinfo}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _validate_url(name: str, value: str, allowed_schemes: frozenset[str]) -> None:
    parts = urlsplit(value)
    if parts.scheme not in allowed_schemes or not parts.netloc or not parts.hostname:
        expected = " or ".join(sorted(allowed_schemes))
        raise ValueError(f"{name} must be a valid {expected} URL.")


def _validate_positive_timeout(name: str, value: float) -> None:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive, got {value}.")


def _parse_bool_env(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if not normalized:
        return default
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"Environment variable {name} must be a boolean.")


@dataclass(frozen=True)
class BffSettings:
    redis_url: str = field(repr=False)
    api_url: str
    auth_url: str
    api_timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS
    auth_timeout_seconds: float = DEFAULT_AUTH_TIMEOUT_SECONDS
    redis_connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS
    redis_socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS
    refresh_lock_ttl_seconds: float = DEFAULT_REFRESH_LOCK_TTL_SECONDS
    refresh_lock_wait_timeout_seconds: float = DEFAULT_REFRESH_LOCK_WAIT_TIMEOUT_SECONDS
    cookie_secure: bool = False
    demo_account_enabled: bool = True
    demo_password: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        _validate_url("redis_url", self.redis_url, _REDIS_SCHEMES)
        _validate_url("api_url", self.api_url, _HTTP_SCHEMES)
        _validate_url("auth_url", self.auth_url, _HTTP_SCHEMES)
        _validate_positive_timeout("api_timeout_seconds", self.api_timeout_seconds)
        _validate_positive_timeout("auth_timeout_seconds", self.auth_timeout_seconds)
        _validate_positive_timeout(
            "redis_connect_timeout_seconds", self.redis_connect_timeout_seconds
        )
        _validate_positive_timeout(
            "redis_socket_timeout_seconds", self.redis_socket_timeout_seconds
        )
        _validate_positive_timeout("refresh_lock_ttl_seconds", self.refresh_lock_ttl_seconds)
        _validate_positive_timeout(
            "refresh_lock_wait_timeout_seconds", self.refresh_lock_wait_timeout_seconds
        )

    def __repr__(self) -> str:
        return (
            f"BffSettings("
            f"redis_url={redact_url(self.redis_url)!r}, "
            f"api_url={redact_url(self.api_url)!r}, "
            f"auth_url={redact_url(self.auth_url)!r}, "
            f"api_timeout_seconds={self.api_timeout_seconds!r}, "
            f"auth_timeout_seconds={self.auth_timeout_seconds!r}, "
            f"redis_connect_timeout_seconds={self.redis_connect_timeout_seconds!r}, "
            f"redis_socket_timeout_seconds={self.redis_socket_timeout_seconds!r}, "
            f"refresh_lock_ttl_seconds={self.refresh_lock_ttl_seconds!r}, "
            f"refresh_lock_wait_timeout_seconds={self.refresh_lock_wait_timeout_seconds!r}, "
            f"cookie_secure={self.cookie_secure!r}, "
            f"demo_account_enabled={self.demo_account_enabled!r})"
        )


def get_bff_settings(environ: Mapping[str, str] | None = None) -> BffSettings:
    """Load BFF settings from environment variables."""
    env = os.environ if environ is None else environ
    redis_url = env.get("REDIS_URL", DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL
    api_url = env.get("API_URL", DEFAULT_API_URL).strip() or DEFAULT_API_URL
    auth_url = env.get("AUTH_URL", DEFAULT_AUTH_URL).strip() or DEFAULT_AUTH_URL
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        cookie_secure=_parse_bool_env(env, "COOKIE_SECURE", False),
        demo_account_enabled=_parse_bool_env(env, "DEMO_ACCOUNT_ENABLED", True),
        demo_password=env.get("DEMO_PASSWORD", ""),
    )
