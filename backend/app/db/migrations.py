from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import URL

from app.db.settings import normalize_database_url

ALEMBIC_INI_PATH = Path(__file__).resolve().parents[2] / "alembic.ini"


def build_alembic_config(database_url: str | URL | None = None) -> Config:
    """Build an Alembic Config, optionally overriding the target database URL."""
    config = Config(str(ALEMBIC_INI_PATH))
    if database_url is not None:
        config.attributes["database_url"] = normalize_database_url(database_url)
    return config


def upgrade_database(database_url: str | URL | None = None, revision: str = "head") -> None:
    """Apply Alembic migrations up to the given revision."""
    command.upgrade(build_alembic_config(database_url), revision)


def downgrade_database(database_url: str | URL | None = None, revision: str = "base") -> None:
    """Revert Alembic migrations down to the given revision."""
    command.downgrade(build_alembic_config(database_url), revision)


def check_database_migrations(database_url: str | URL | None = None) -> None:
    """Verify that applied migrations match the SQLAlchemy models."""
    command.check(build_alembic_config(database_url))
