import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.db.settings import DatabaseSettings, get_database_settings

DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True)
class ApiSettings:
    database: DatabaseSettings
    gemini_api_key: str = field(default="", repr=False)
    health_check_timeout_seconds: float = DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if self.health_check_timeout_seconds <= 0:
            raise ValueError(
                "health_check_timeout_seconds must be positive, "
                f"got {self.health_check_timeout_seconds}."
            )

    @property
    def sample_mode(self) -> bool:
        return not self.gemini_api_key


def get_api_settings(environ: Mapping[str, str] | None = None) -> ApiSettings:
    """Load core API settings from environment variables."""
    env = os.environ if environ is None else environ
    database = get_database_settings(env)
    gemini_api_key = env.get("GEMINI_API_KEY", "").strip()
    return ApiSettings(
        database=database,
        gemini_api_key=gemini_api_key,
    )
