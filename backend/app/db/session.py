from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.db.settings import DatabaseSettings, get_database_settings, normalize_database_url


def create_db_engine(
    settings: DatabaseSettings | None = None,
    *,
    database_url: str | URL | None = None,
) -> Engine:
    """Create a synchronous SQLAlchemy 2 engine for PostgreSQL."""
    if settings is not None:
        resolved = settings
    elif database_url is not None:
        resolved = DatabaseSettings(url=normalize_database_url(database_url))
    else:
        resolved = get_database_settings()

    return create_engine(
        resolved.url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": resolved.connect_timeout},
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory bound to the given engine."""
    return sessionmaker(bind=engine, class_=Session, autoflush=False, expire_on_commit=False)


@contextmanager
def session_scope(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    """Provide a session that rolls back on exception and always closes."""
    session = session_factory()
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def create_health_check_engine(
    database_url: str | URL,
    *,
    timeout_seconds: int = 2,
) -> Engine:
    """Create a short-timeout, non-pooled SQLAlchemy engine for readiness probes."""
    if timeout_seconds < 1:
        raise ValueError(f"timeout_seconds must be at least 1, got {timeout_seconds}.")

    resolved_url = normalize_database_url(database_url)
    existing_options = resolved_url.query.get("options")
    timeout_option = f"-c statement_timeout={timeout_seconds * 1000}"
    if isinstance(existing_options, tuple):
        option_parts = [*existing_options, timeout_option]
    elif existing_options:
        option_parts = [existing_options, timeout_option]
    else:
        option_parts = [timeout_option]
    combined_options = " ".join(option_parts)

    probe_url = resolved_url.difference_update_query(("connect_timeout", "options"))
    return create_engine(
        probe_url,
        poolclass=NullPool,
        connect_args={
            "connect_timeout": timeout_seconds,
            "options": combined_options,
        },
    )


def check_database_health(engine: Engine) -> None:
    """Verify the database responds to a trivial query."""
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
