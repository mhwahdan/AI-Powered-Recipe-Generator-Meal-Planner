import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from app.ai.interface import DEFAULT_GEMINI_MODEL as DEFAULT_GEMINI_MODEL
from app.db.settings import DatabaseSettings, get_database_settings
from app.shared.urls import redact_url

DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2.0
DEFAULT_AUTH_URL = "http://auth-service:9999"
DEFAULT_JWKS_TIMEOUT_SECONDS = 3.0
DEFAULT_REDIS_URL = "redis://redis:6379/0"
DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS = 2.0
DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS = 2.0
DEFAULT_REDIS_GUARD_TIMEOUT_SECONDS = 0.5
DEFAULT_DAILY_GENERATION_LIMIT = 40
DEFAULT_DEMO_DAILY_GENERATION_LIMIT = 20
DEFAULT_RECIPE_SEARCH_TIMEOUT_SECONDS = 6.0

_HTTP_SCHEMES = frozenset({"http", "https"})


def _validate_positive_int(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive whole number, got {value!r}.")


def _parse_positive_int_env(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    normalized = raw.strip()
    if not normalized:
        return default
    if not (normalized.isascii() and normalized.isdigit()):
        raise ValueError(
            f"Environment variable {name} must be a positive whole number, got {raw!r}."
        )
    parsed = int(normalized)
    if parsed <= 0:
        raise ValueError(
            f"Environment variable {name} must be a positive whole number, got {raw!r}."
        )
    return parsed


@dataclass(frozen=True)
class ApiSettings:
    database: DatabaseSettings
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    health_check_timeout_seconds: float = DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS
    auth_url: str = DEFAULT_AUTH_URL
    jwks_timeout_seconds: float = DEFAULT_JWKS_TIMEOUT_SECONDS
    redis_url: str = field(default=DEFAULT_REDIS_URL, repr=False)
    redis_connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS
    redis_socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS
    redis_guard_timeout_seconds: float = DEFAULT_REDIS_GUARD_TIMEOUT_SECONDS
    daily_generation_limit: int = DEFAULT_DAILY_GENERATION_LIMIT
    demo_daily_generation_limit: int = DEFAULT_DEMO_DAILY_GENERATION_LIMIT
    recipe_tools_url: str = ""
    recipe_search_timeout_seconds: float = DEFAULT_RECIPE_SEARCH_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        normalized_model = self.gemini_model.strip() or DEFAULT_GEMINI_MODEL
        object.__setattr__(self, "gemini_model", normalized_model)
        normalized_redis_url = self.redis_url.strip() or DEFAULT_REDIS_URL
        object.__setattr__(self, "redis_url", normalized_redis_url)
        normalized_recipe_tools_url = self.recipe_tools_url.strip()
        object.__setattr__(self, "recipe_tools_url", normalized_recipe_tools_url)
        if normalized_recipe_tools_url:
            parts = urlsplit(normalized_recipe_tools_url)
            if parts.scheme not in _HTTP_SCHEMES or not parts.netloc or not parts.hostname:
                raise ValueError("recipe_tools_url must be a valid http or https URL.")
        if (
            not math.isfinite(self.recipe_search_timeout_seconds)
            or self.recipe_search_timeout_seconds <= 0
        ):
            raise ValueError(
                "recipe_search_timeout_seconds must be positive, "
                f"got {self.recipe_search_timeout_seconds}."
            )
        if self.health_check_timeout_seconds <= 0:
            raise ValueError(
                "health_check_timeout_seconds must be positive, "
                f"got {self.health_check_timeout_seconds}."
            )
        if not self.auth_url.strip():
            raise ValueError("auth_url must not be empty.")
        if self.jwks_timeout_seconds <= 0:
            raise ValueError(
                f"jwks_timeout_seconds must be positive, got {self.jwks_timeout_seconds}."
            )
        if self.redis_connect_timeout_seconds <= 0:
            raise ValueError("redis_connect_timeout_seconds must be positive.")
        if self.redis_socket_timeout_seconds <= 0:
            raise ValueError("redis_socket_timeout_seconds must be positive.")
        if self.redis_guard_timeout_seconds <= 0:
            raise ValueError("redis_guard_timeout_seconds must be positive.")
        _validate_positive_int("daily_generation_limit", self.daily_generation_limit)
        _validate_positive_int("demo_daily_generation_limit", self.demo_daily_generation_limit)

    def __repr__(self) -> str:
        return (
            f"ApiSettings("
            f"database={self.database!r}, "
            f"gemini_model={self.gemini_model!r}, "
            f"auth_url={redact_url(self.auth_url)!r}, "
            f"redis_url={redact_url(self.redis_url)!r}, "
            f"daily_generation_limit={self.daily_generation_limit!r}, "
            f"demo_daily_generation_limit={self.demo_daily_generation_limit!r}, "
            f"recipe_tools_url={redact_url(self.recipe_tools_url)!r})"
        )

    @property
    def sample_mode(self) -> bool:
        return not self.gemini_api_key.strip()

    @property
    def jwks_url(self) -> str:
        return f"{self.auth_url.rstrip('/')}/.well-known/jwks.json"


def get_api_settings(environ: Mapping[str, str] | None = None) -> ApiSettings:
    """Load core API settings from environment variables."""
    env = os.environ if environ is None else environ
    database = get_database_settings(env)
    gemini_api_key = env.get("GEMINI_API_KEY", "").strip()
    gemini_model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    redis_url = env.get("REDIS_URL", DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL
    daily_generation_limit = _parse_positive_int_env(
        env, "DAILY_GENERATION_LIMIT", DEFAULT_DAILY_GENERATION_LIMIT
    )
    demo_daily_generation_limit = _parse_positive_int_env(
        env, "DEMO_DAILY_GENERATION_LIMIT", DEFAULT_DEMO_DAILY_GENERATION_LIMIT
    )
    recipe_tools_url = env.get("RECIPE_TOOLS_URL", "").strip()
    return ApiSettings(
        database=database,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        redis_url=redis_url,
        daily_generation_limit=daily_generation_limit,
        demo_daily_generation_limit=demo_daily_generation_limit,
        recipe_tools_url=recipe_tools_url,
    )
