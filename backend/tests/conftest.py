import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from tests import clear_bff_env, clear_core_api_env

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://postgres:postgres@127.0.0.1:55432/meal_planner_test"
)
DEFAULT_TEST_AUTH_URL = "http://127.0.0.1:59999"
DEFAULT_TEST_REDIS_URL = "redis://127.0.0.1:56379/0"


def pytest_configure(config: pytest.Config) -> None:
    """Ensure app env vars are cleared before any test module imports app code."""
    _ = config
    clear_core_api_env()
    clear_bff_env()


def resolve_test_database_url(raw_url: str | None = None) -> URL:
    """Resolve and validate the dedicated test database URL."""
    from app.db.settings import normalize_database_url

    candidate = (
        raw_url if raw_url is not None else os.environ.get("TEST_DATABASE_URL")
    ) or DEFAULT_TEST_DATABASE_URL
    url = normalize_database_url(candidate)
    if not url.database or not url.database.endswith("_test"):
        raise ValueError(
            f"Tests must run against a dedicated '*_test' database, got {url.database!r}."
        )
    return url


def resolve_test_auth_url(raw_url: str | None = None) -> str:
    """Resolve the Supabase Auth URL used by integration tests."""
    candidate = raw_url if raw_url is not None else os.environ.get("TEST_AUTH_URL")
    return (candidate or DEFAULT_TEST_AUTH_URL).strip().rstrip("/")


def resolve_test_redis_url(raw_url: str | None = None) -> str:
    """Resolve the Redis URL used by integration tests."""
    candidate = raw_url if raw_url is not None else os.environ.get("TEST_REDIS_URL")
    return (candidate or DEFAULT_TEST_REDIS_URL).strip()


def _truncate_app_tables(engine: Engine) -> None:
    from app.db.base import APP_SCHEMA

    with engine.begin() as connection:
        table_names = (
            connection.execute(
                text(
                    """
                    SELECT tablename
                    FROM pg_tables
                    WHERE schemaname = :schema AND tablename <> 'alembic_version'
                    ORDER BY tablename
                    """
                ),
                {"schema": APP_SCHEMA},
            )
            .scalars()
            .all()
        )
        if not table_names:
            return
        quoted_tables = ", ".join(
            f'"{APP_SCHEMA}"."{name.replace(chr(34), chr(34) * 2)}"' for name in table_names
        )
        connection.execute(text(f"TRUNCATE TABLE {quoted_tables} RESTART IDENTITY CASCADE"))


def _psycopg_conninfo(url: URL) -> str:
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _create_app_schema(database_url: URL) -> None:
    from app.db.base import APP_SCHEMA

    with psycopg.connect(_psycopg_conninfo(database_url), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(APP_SCHEMA)))


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    return resolve_test_database_url()


@pytest.fixture(scope="session")
def test_auth_url() -> str:
    return resolve_test_auth_url()


@pytest.fixture(scope="session")
def test_redis_url() -> str:
    return resolve_test_redis_url()


@pytest.fixture(scope="session")
def _session_db_engine(test_database_url: URL) -> Iterator[Engine]:
    from app.db.migrations import upgrade_database
    from app.db.session import create_db_engine

    _create_app_schema(test_database_url)
    upgrade_database(test_database_url)
    engine = create_db_engine(database_url=test_database_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_engine(_session_db_engine: Engine) -> Iterator[Engine]:
    """Provide a database engine with all app tables cleaned before and after each test."""
    _truncate_app_tables(_session_db_engine)
    try:
        yield _session_db_engine
    finally:
        _truncate_app_tables(_session_db_engine)


@pytest.fixture()
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Provide a SQLAlchemy session connected to the cleaned test database."""
    from app.db.session import create_session_factory

    session_factory = create_session_factory(db_engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def uninitialized_database_url(test_database_url: URL) -> Iterator[URL]:
    """Create and drop a brand-new empty PostgreSQL database without the app schema."""
    db_name = f"meal_planner_empty_{uuid.uuid4().hex[:8]}_test"
    maintenance_url = test_database_url.set(database="postgres")
    with psycopg.connect(_psycopg_conninfo(maintenance_url), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
    target_url = test_database_url.set(database=db_name)
    try:
        yield target_url
    finally:
        with psycopg.connect(_psycopg_conninfo(maintenance_url), autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
            )


@pytest.fixture()
def empty_database_url(uninitialized_database_url: URL) -> URL:
    """Provide an empty PostgreSQL database with the app schema already created."""
    _create_app_schema(uninitialized_database_url)
    return uninitialized_database_url
