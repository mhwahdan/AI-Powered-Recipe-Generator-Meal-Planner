import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import URL

DEFAULT_DB_HOST = "127.0.0.1"
DEFAULT_DB_PORT = 5432
DEFAULT_DB_CONNECT_TIMEOUT = 5
DEFAULT_AUTH_KEY_FILE = Path("/auth-key/signing.env")


@dataclass(frozen=True)
class SetupSettings:
    host: str
    port: int
    database: str
    admin_user: str
    admin_password: str = field(repr=False)
    app_db_password: str = field(repr=False)
    auth_db_password: str = field(repr=False)
    auth_key_file: Path = DEFAULT_AUTH_KEY_FILE
    connect_timeout: int = DEFAULT_DB_CONNECT_TIMEOUT

    def __post_init__(self) -> None:
        for name, value in (
            ("host", self.host),
            ("database", self.database),
            ("admin_user", self.admin_user),
            ("admin_password", self.admin_password),
            ("app_db_password", self.app_db_password),
            ("auth_db_password", self.auth_db_password),
        ):
            if not value:
                raise ValueError(f"{name} must not be empty.")
        if not 1 <= self.port <= 65535:
            raise ValueError(f"port must be between 1 and 65535, got {self.port}.")
        if self.connect_timeout <= 0:
            raise ValueError(f"connect_timeout must be positive, got {self.connect_timeout}.")

    @property
    def app_url(self) -> URL:
        return URL.create(
            drivername="postgresql+psycopg",
            username="app",
            password=self.app_db_password,
            host=self.host,
            port=self.port,
            database=self.database,
        )


def _require_env(env: Mapping[str, str], name: str, *, strip: bool = True) -> str:
    raw = env.get(name, "")
    value = raw.strip() if strip else raw
    if not value:
        raise ValueError(f"Required environment variable {name} is missing or empty.")
    return value


def _parse_int_env(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"Environment variable {name} must be an integer.") from None


def get_setup_settings(environ: Mapping[str, str] | None = None) -> SetupSettings:
    """Load setup command settings from environment variables."""
    env = os.environ if environ is None else environ
    host = env.get("DB_HOST", DEFAULT_DB_HOST).strip() or DEFAULT_DB_HOST
    port = _parse_int_env(env, "DB_PORT", DEFAULT_DB_PORT)
    connect_timeout = _parse_int_env(env, "DB_CONNECT_TIMEOUT", DEFAULT_DB_CONNECT_TIMEOUT)
    raw_key_file = env.get("AUTH_KEY_FILE", "").strip()
    auth_key_file = Path(raw_key_file) if raw_key_file else DEFAULT_AUTH_KEY_FILE

    return SetupSettings(
        host=host,
        port=port,
        database=_require_env(env, "POSTGRES_DB"),
        admin_user=_require_env(env, "POSTGRES_USER"),
        admin_password=_require_env(env, "POSTGRES_PASSWORD", strip=False),
        app_db_password=_require_env(env, "APP_DB_PASSWORD", strip=False),
        auth_db_password=_require_env(env, "AUTH_DB_PASSWORD", strip=False),
        auth_key_file=auth_key_file,
        connect_timeout=connect_timeout,
    )
