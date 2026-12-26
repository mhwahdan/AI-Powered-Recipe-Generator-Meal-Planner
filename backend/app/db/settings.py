import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from sqlalchemy.engine import URL, make_url

_POSTGRES_DRIVERS = frozenset({"postgres", "postgresql", "postgresql+psycopg"})
_TRUTHY_VALUES = frozenset({"1", "true", "yes"})


def normalize_database_url(raw_url: str | URL) -> URL:
    """Parse a PostgreSQL URL and normalize its driver to postgresql+psycopg."""
    url = make_url(raw_url) if isinstance(raw_url, str) else raw_url
    if url.drivername not in _POSTGRES_DRIVERS:
        raise ValueError(f"Unsupported database driver {url.drivername!r}; expected PostgreSQL.")
    return url.set(drivername="postgresql+psycopg")


@dataclass(frozen=True)
class DatabaseSettings:
    url: URL = field(repr=False)
    connect_timeout: int = 5
    echo: bool = False

    @property
    def redacted_url(self) -> str:
        return self.url.render_as_string(hide_password=True)

    def __repr__(self) -> str:
        return (
            f"DatabaseSettings(url={self.redacted_url!r}, "
            f"connect_timeout={self.connect_timeout!r}, echo={self.echo!r})"
        )


def _parse_bool(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in _TRUTHY_VALUES


def get_database_settings(environ: Mapping[str, str] | None = None) -> DatabaseSettings:
    """Load database settings from environment variables."""
    env = os.environ if environ is None else environ
    raw_url = env.get("DATABASE_URL", "").strip()
    if raw_url:
        url = normalize_database_url(raw_url)
    else:
        host = env.get("DB_HOST", "127.0.0.1")
        port = int(env.get("DB_PORT", "5432"))
        database = env.get("DB_NAME", "meal_planner")
        username = env.get("DB_USER", "app")
        password = env.get("APP_DB_PASSWORD", "")
        url = URL.create(
            drivername="postgresql+psycopg",
            username=username,
            password=password,
            host=host,
            port=port,
            database=database,
        )

    connect_timeout = int(env.get("DB_CONNECT_TIMEOUT", "5"))
    echo = _parse_bool(env.get("DB_ECHO"))
    return DatabaseSettings(url=url, connect_timeout=connect_timeout, echo=echo)
