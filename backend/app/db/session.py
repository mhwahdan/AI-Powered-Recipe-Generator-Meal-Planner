import threading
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
        hide_parameters=True,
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


class DatabaseRuntime:
    """Lazily initializes a SQLAlchemy engine/session factory and disposes only what it owns."""

    def __init__(self, settings: DatabaseSettings, *, engine: Engine | None = None) -> None:
        self._settings = settings
        self._engine = engine
        self._owns_engine = engine is None
        self._session_factory: sessionmaker[Session] | None = None
        self._lock = threading.Lock()

    def _get_session_factory(self) -> sessionmaker[Session]:
        factory = self._session_factory
        if factory is not None:
            return factory
        with self._lock:
            if self._session_factory is None:
                if self._engine is None:
                    self._engine = create_db_engine(self._settings)
                self._session_factory = create_session_factory(self._engine)
            return self._session_factory

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        with session_scope(self._get_session_factory()) as session:
            yield session

    def close(self) -> None:
        with self._lock:
            engine = self._engine
            owns_engine = self._owns_engine
            self._session_factory = None
            if owns_engine:
                self._engine = None
        if owns_engine and engine is not None:
            engine.dispose()
