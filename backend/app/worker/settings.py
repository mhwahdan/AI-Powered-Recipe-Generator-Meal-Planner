import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.ai.interface import DEFAULT_GEMINI_MODEL as DEFAULT_GEMINI_MODEL
from app.ai.sample import DEFAULT_SAMPLE_PLAN_DELAY_SECONDS
from app.db.settings import DatabaseSettings, get_database_settings
from app.shared.urls import redact_url

DEFAULT_REDIS_URL = "redis://redis:6379/0"


@dataclass(frozen=True)
class WorkerSettings:
    database: DatabaseSettings
    redis_url: str = field(default=DEFAULT_REDIS_URL, repr=False)
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    sample_plan_delay_seconds: float = DEFAULT_SAMPLE_PLAN_DELAY_SECONDS

    def __post_init__(self) -> None:
        object.__setattr__(self, "redis_url", self.redis_url.strip() or DEFAULT_REDIS_URL)
        object.__setattr__(self, "gemini_model", self.gemini_model.strip() or DEFAULT_GEMINI_MODEL)
        if self.sample_plan_delay_seconds < 0:
            raise ValueError("sample_plan_delay_seconds must not be negative.")

    def __repr__(self) -> str:
        return (
            f"WorkerSettings("
            f"database={self.database!r}, "
            f"redis_url={redact_url(self.redis_url)!r}, "
            f"gemini_model={self.gemini_model!r}, "
            f"sample_plan_delay_seconds={self.sample_plan_delay_seconds!r})"
        )


def get_worker_settings(environ: Mapping[str, str] | None = None) -> WorkerSettings:
    """Load worker settings from environment variables."""
    env = os.environ if environ is None else environ
    raw_delay = env.get("SAMPLE_PLAN_DELAY_SECONDS", "").strip()
    delay = float(raw_delay) if raw_delay else DEFAULT_SAMPLE_PLAN_DELAY_SECONDS
    return WorkerSettings(
        database=get_database_settings(env),
        redis_url=env.get("REDIS_URL", DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL,
        gemini_api_key=env.get("GEMINI_API_KEY", "").strip(),
        gemini_model=env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL,
        sample_plan_delay_seconds=delay,
    )
