import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.db.settings import DatabaseSettings, get_database_settings

DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2


@dataclass(frozen=True)
class ApiSettings:
    database: DatabaseSettings
    gemini_api_key: str = field(default="", repr=False)
    health_check_timeout_seconds: int = DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS

    @property
    def sample_mode(self) -> bool:
        return not self.gemini_api_key


def get_api_settings(environ: Mapping[str, str] | None = None) -> ApiSettings:
    """Load core API settings from environment variables."""
    env = os.environ if environ is None else environ
    database = get_database_settings(env)
    gemini_api_key = env.get("GEMINI_API_KEY", "").strip()
    raw_timeout = env.get(
        "DB_HEALTH_CHECK_TIMEOUT",
        str(DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS),
    ).strip()
    health_check_timeout_seconds = int(raw_timeout)
    if health_check_timeout_seconds < 1:
        raise ValueError(
            f"DB_HEALTH_CHECK_TIMEOUT must be at least 1, got {health_check_timeout_seconds}."
        )
    return ApiSettings(
        database=database,
        gemini_api_key=gemini_api_key,
        health_check_timeout_seconds=health_check_timeout_seconds,
    )
