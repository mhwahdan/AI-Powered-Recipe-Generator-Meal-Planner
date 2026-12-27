import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.db.settings import DatabaseSettings, get_database_settings

DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2.0
DEFAULT_AUTH_URL = "http://auth:9999"
DEFAULT_JWKS_TIMEOUT_SECONDS = 3.0
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"


@dataclass(frozen=True)
class ApiSettings:
    database: DatabaseSettings
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    health_check_timeout_seconds: float = DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS
    auth_url: str = DEFAULT_AUTH_URL
    jwks_timeout_seconds: float = DEFAULT_JWKS_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        normalized_model = self.gemini_model.strip() or DEFAULT_GEMINI_MODEL
        object.__setattr__(self, "gemini_model", normalized_model)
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
    return ApiSettings(
        database=database,
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
    )
