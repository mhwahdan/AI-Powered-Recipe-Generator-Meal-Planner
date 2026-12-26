from collections.abc import MutableMapping
from logging.config import fileConfig
from typing import Any, Literal

from alembic import context
from sqlalchemy import Connection, text
from sqlalchemy.engine import URL
from sqlalchemy.schema import CreateSchema

from app.db.base import APP_SCHEMA, Base
from app.db.session import create_db_engine
from app.db.settings import get_database_settings, normalize_database_url

config = context.config

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_name(
    name: str | None,
    type_: Literal[
        "schema",
        "table",
        "column",
        "index",
        "unique_constraint",
        "foreign_key_constraint",
        "check_constraint",
    ],
    _parent_names: MutableMapping[
        Literal["schema_name", "table_name", "schema_qualified_table_name"],
        str | None,
    ],
) -> bool:
    if type_ == "schema":
        return name == APP_SCHEMA
    return True


def _resolve_url() -> URL:
    attr_url: Any = config.attributes.get("database_url")
    if attr_url is not None:
        return normalize_database_url(attr_url)
    option_url = config.get_main_option("sqlalchemy.url")
    if option_url:
        return normalize_database_url(option_url)
    return get_database_settings().url


def _ensure_app_schema(connection: Connection) -> None:
    exists = connection.execute(
        text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema"),
        {"schema": APP_SCHEMA},
    ).scalar_one_or_none()
    if exists is None:
        connection.execute(CreateSchema(APP_SCHEMA, if_not_exists=True))


def _configure_and_run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema=APP_SCHEMA,
        include_schemas=True,
        include_name=include_name,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    url = _resolve_url()
    context.configure(
        url=url.render_as_string(hide_password=False),
        target_metadata=target_metadata,
        version_table_schema=APP_SCHEMA,
        include_schemas=True,
        include_name=include_name,
        compare_type=True,
        compare_server_default=True,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    provided_connection: Connection | None = config.attributes.get("connection")
    if provided_connection is not None:
        _ensure_app_schema(provided_connection)
        _configure_and_run(provided_connection)
        return

    connectable = create_db_engine(database_url=_resolve_url())
    try:
        with connectable.connect() as connection:
            _ensure_app_schema(connection)
            # Commit schema check/creation before Alembic starts its transaction so
            # SQLAlchemy 2 autobegin does not prevent Alembic from committing migrations.
            connection.commit()
            _configure_and_run(connection)
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
