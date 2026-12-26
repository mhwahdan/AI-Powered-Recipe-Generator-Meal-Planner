import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.db.settings import DatabaseSettings, get_database_settings

DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2.0
DEFAULT_AUTH_URL = "http://auth:9999"
DEFAULT_JWT_ISSUER = "meal-planner-auth"
DEFAULT_JWT_AUDIENCE = "authenticated"
DEFAULT_JWKS_TIMEOUT_SECONDS = 10.0
DEFAULT_JWKS_CACHE_TTL_SECONDS = 600.0
DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS = 10.0


@dataclass(frozen=True)
class ApiSettings:
    database: DatabaseSettings
    gemini_api_key: str = field(default="", repr=False)
    health_check_timeout_seconds: float = DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS
    auth_url: str = DEFAULT_AUTH_URL
    jwt_issuer: str = DEFAULT_JWT_ISSUER
    jwt_audience: str = DEFAULT_JWT_AUDIENCE
    jwks_timeout_seconds: float = DEFAULT_JWKS_TIMEOUT_SECONDS
    jwks_cache_ttl_seconds: float = DEFAULT_JWKS_CACHE_TTL_SECONDS
    jwks_min_refresh_interval_seconds: float = DEFAULT_JWKS_MIN_REFRESH_INTERVAL_SECONDS

    def __post_init__(self) -> None:
        if self.health_check_timeout_seconds <= 0:
            raise ValueError(
                "health_check_timeout_seconds must be positive, "
                f"got {self.health_check_timeout_seconds}."
            )
        if not self.auth_url.strip():
            raise ValueError("auth_url must not be empty.")
        if not self.jwt_issuer.strip():
            raise ValueError("jwt_issuer must not be empty.")
        if not self.jwt_audience.strip():
            raise ValueError("jwt_audience must not be empty.")
        if self.jwks_timeout_seconds <= 0:
            raise ValueError(
                f"jwks_timeout_seconds must be positive, got {self.jwks_timeout_seconds}."
            )
        if self.jwks_cache_ttl_seconds <= 0:
            raise ValueError(
                f"jwks_cache_ttl_seconds must be positive, got {self.jwks_cache_ttl_seconds}."
            )
        if self.jwks_min_refresh_interval_seconds < 0:
            raise ValueError(
                "jwks_min_refresh_interval_seconds must be non-negative, "
                f"got {self.jwks_min_refresh_interval_seconds}."
            )

    @property
    def sample_mode(self) -> bool:
        return not self.gemini_api_key

    @property
    def jwks_url(self) -> str:
        return f"{self.auth_url.rstrip('/')}/.well-known/jwks.json"


def get_api_settings(environ: Mapping[str, str] | None = None) -> ApiSettings:
    """Load core API settings from environment variables."""
    env = os.environ if environ is None else environ
    database = get_database_settings(env)
    gemini_api_key = env.get("GEMINI_API_KEY", "").strip()
    return ApiSettings(
        database=database,
        gemini_api_key=gemini_api_key,
    )
