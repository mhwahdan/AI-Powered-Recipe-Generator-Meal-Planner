from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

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
        echo=resolved.echo,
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
