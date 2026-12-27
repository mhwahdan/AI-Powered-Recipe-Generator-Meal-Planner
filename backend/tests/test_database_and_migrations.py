import logging
import uuid

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Column, Engine, Integer, MetaData, Table, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.db.base import APP_SCHEMA, NAMING_CONVENTION, Base
from app.db.migrations import build_alembic_config, downgrade_database, upgrade_database
from app.db.session import create_db_engine, create_session_factory, session_scope
from app.db.settings import get_database_settings
from app.setup.main import run_setup
from app.setup.settings import SetupSettings
from tests.conftest import _truncate_app_tables, resolve_test_database_url


def test_base_metadata_uses_app_schema() -> None:
    """GEN-09: SQLAlchemy models target the app schema with explicit naming conventions."""
    assert Base.metadata.schema == APP_SCHEMA
    assert APP_SCHEMA == "app"
    assert set(NAMING_CONVENTION.keys()) == {"pk", "fk", "uq", "ix", "ck"}


def test_database_settings_from_env_and_password_masking() -> None:
    """GEN-08, GEN-09: database settings normalize driver and never leak passwords."""
    url_settings = get_database_settings(
        {"DATABASE_URL": "postgresql://app:s3cr3t@db.internal:5432/meal_planner"}
    )
    assert url_settings.url.drivername == "postgresql+psycopg"
    assert url_settings.url.host == "db.internal"
    assert url_settings.url.port == 5432
    assert url_settings.url.database == "meal_planner"
    assert "s3cr3t" not in repr(url_settings)
    assert "s3cr3t" not in str(url_settings)
    assert "s3cr3t" not in url_settings.redacted_url

    special_password = "p@ss:w/rd#1%2"
    fallback_settings = get_database_settings(
        {
            "DB_HOST": "localhost",
            "DB_PORT": "55432",
            "DB_NAME": "meal_planner_test",
            "DB_USER": "app",
            "APP_DB_PASSWORD": special_password,
            "DB_CONNECT_TIMEOUT": "3",
            "DB_ECHO": "true",
        }
    )
    assert fallback_settings.url.drivername == "postgresql+psycopg"
    assert fallback_settings.url.password == special_password
    assert fallback_settings.url.port == 55432
    assert fallback_settings.connect_timeout == 3
    assert not hasattr(fallback_settings, "echo")
    assert special_password not in repr(fallback_settings)
    assert special_password not in str(fallback_settings)
    assert special_password not in fallback_settings.redacted_url

    engine = create_db_engine(fallback_settings)
    try:
        assert not engine.echo
    finally:
        engine.dispose()

    with pytest.raises(ValueError, match="PostgreSQL"):
        get_database_settings({"DATABASE_URL": "sqlite:///local.db"})


def test_engine_and_session_scope_connect_to_postgres(
    db_engine: Engine, db_session: Session
) -> None:
    """GEN-09: SQLAlchemy engine connects to PostgreSQL and session_scope rolls back on error."""
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1

    factory = create_session_factory(db_engine)
    with pytest.raises(RuntimeError, match="boom"), session_scope(factory) as session:
        session.execute(text("SELECT 1"))
        raise RuntimeError("boom")

    with session_scope(factory) as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1


def test_engine_hides_bound_parameters_in_database_errors(db_engine: Engine) -> None:
    """GEN-04, GEN-08: SQLAlchemy errors never include bound recipe parameters."""
    assert db_engine.hide_parameters is True
    marker = "secret-recipe-marker-xyz"
    with pytest.raises(DataError) as exc_info, db_engine.connect() as connection:
        connection.execute(
            text("SELECT id FROM app.recipes WHERE title = :recipe_text AND 1 / :divisor = 1"),
            {"recipe_text": marker, "divisor": 0},
        )
    assert marker not in str(exc_info.value)
    assert marker not in repr(exc_info.value)


def _get_app_tables(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    """
                    SELECT tablename
                    FROM pg_tables
                    WHERE schemaname = :schema
                    ORDER BY tablename
                    """
                ),
                {"schema": APP_SCHEMA},
            )
            .scalars()
            .all()
        )


def _get_current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"version_table_schema": APP_SCHEMA},
        )
        return context.get_current_revision()


def _has_app_schema(engine: Engine) -> bool:
    with engine.connect() as connection:
        found = connection.execute(
            text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema"),
            {"schema": APP_SCHEMA},
        ).scalar_one_or_none()
    return found is not None


def test_migrations_fail_when_app_schema_is_missing(uninitialized_database_url: URL) -> None:
    """GEN-09, SET-02: migrations fail without creating schema app when setup has not run."""
    engine = create_db_engine(database_url=uninitialized_database_url)
    try:
        assert _has_app_schema(engine) is False

        with pytest.raises(ProgrammingError):
            upgrade_database(uninitialized_database_url)

        assert _has_app_schema(engine) is False
    finally:
        engine.dispose()


def test_migrations_run_on_empty_database_and_can_be_undone(empty_database_url: URL) -> None:
    """GEN-09: migrations apply cleanly to an empty database, are idempotent, and downgrade."""
    engine = create_db_engine(database_url=empty_database_url)
    try:
        assert _has_app_schema(engine) is True
        assert _get_app_tables(engine) == []
        assert _get_current_revision(engine) is None

        config = build_alembic_config(empty_database_url)
        expected_head = ScriptDirectory.from_config(config).get_current_head()
        assert expected_head is not None

        upgrade_database(empty_database_url)
        assert _get_current_revision(engine) == expected_head
        assert _get_app_tables(engine) == [
            "alembic_version",
            "generation_jobs",
            "meal_plan_entries",
            "meal_plans",
            "recipe_ingredients",
            "recipes",
        ]

        # Running upgrade a second time must be a safe no-op.
        upgrade_database(empty_database_url)
        assert _get_current_revision(engine) == expected_head

        downgrade_database(empty_database_url, "base")
        assert _get_current_revision(engine) is None
        assert _get_app_tables(engine) == ["alembic_version"]

        # Re-applying after downgrade returns to head.
        upgrade_database(empty_database_url)
        assert _get_current_revision(engine) == expected_head
        assert _get_app_tables(engine) == [
            "alembic_version",
            "generation_jobs",
            "meal_plan_entries",
            "meal_plans",
            "recipe_ingredients",
            "recipes",
        ]
    finally:
        engine.dispose()


def test_recipes_migration_schema_constraints_and_index(empty_database_url: URL) -> None:
    """REC-11, REC-12, REC-13, GEN-09: migration creates exact tables, checks, FK, and index."""
    upgrade_database(empty_database_url)
    engine = create_db_engine(database_url=empty_database_url)
    try:
        with engine.connect() as connection:
            recipe_cols = {
                row[0]: (row[1], row[2], row[3])
                for row in connection.execute(
                    text(
                        """
                        SELECT column_name, data_type, character_maximum_length, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'recipes'
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert recipe_cols == {
                "id": ("uuid", None, "NO"),
                "user_id": ("uuid", None, "NO"),
                "title": ("character varying", 200, "NO"),
                "instructions": ("text", None, "NO"),
                "dietary_tags": ("ARRAY", None, "NO"),
                "servings": ("integer", None, "NO"),
                "total_minutes": ("integer", None, "YES"),
                "created_at": ("timestamp with time zone", None, "NO"),
            }

            ing_cols = {
                row[0]: (row[1], row[2], row[3])
                for row in connection.execute(
                    text(
                        """
                        SELECT column_name, data_type, character_maximum_length, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'recipe_ingredients'
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert ing_cols == {
                "recipe_id": ("uuid", None, "NO"),
                "position": ("integer", None, "NO"),
                "name": ("character varying", 100, "NO"),
                "quantity": ("character varying", 60, "YES"),
            }

            tags_udt = connection.execute(
                text(
                    """
                    SELECT udt_name
                    FROM information_schema.columns
                    WHERE table_schema = :schema
                      AND table_name = 'recipes'
                      AND column_name = 'dietary_tags'
                    """
                ),
                {"schema": APP_SCHEMA},
            ).scalar_one()
            assert tags_udt == "_text"

            fks = connection.execute(
                text(
                    """
                    SELECT
                        src_tbl.relname,
                        dst_ns.nspname,
                        dst_tbl.relname,
                        con.confdeltype
                    FROM pg_constraint con
                    JOIN pg_class src_tbl ON src_tbl.oid = con.conrelid
                    JOIN pg_namespace src_ns ON src_ns.oid = src_tbl.relnamespace
                    JOIN pg_class dst_tbl ON dst_tbl.oid = con.confrelid
                    JOIN pg_namespace dst_ns ON dst_ns.oid = dst_tbl.relnamespace
                    WHERE con.contype = 'f' AND src_ns.nspname = :schema
                    """
                ),
                {"schema": APP_SCHEMA},
            ).all()
            assert sorted(fks) == [
                ("generation_jobs", APP_SCHEMA, "meal_plans", "n"),
                ("meal_plan_entries", APP_SCHEMA, "meal_plans", "c"),
                ("meal_plan_entries", APP_SCHEMA, "recipes", "r"),
                ("recipe_ingredients", APP_SCHEMA, "recipes", "c"),
            ]

            indexdef = connection.execute(
                text(
                    """
                    SELECT indexdef
                    FROM pg_indexes
                    WHERE schemaname = :schema
                      AND tablename = 'recipes'
                      AND indexname = 'ix_recipes_user_id_created_at_id'
                    """
                ),
                {"schema": APP_SCHEMA},
            ).scalar_one()
            assert "(user_id, created_at DESC, id)" in indexdef

        user_id = uuid.uuid4()
        for bad_servings in (0, 13):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO app.recipes
                            (id, user_id, title, instructions, dietary_tags, servings, created_at)
                        VALUES
                            (:id, :user_id, 'Test', 'Cook.', ARRAY[]::text[], :servings, NOW())
                        """
                    ),
                    {"id": uuid.uuid4(), "user_id": user_id, "servings": bad_servings},
                )

        for bad_minutes in (0, 10081):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO app.recipes
                            (id, user_id, title, instructions, dietary_tags,
                             servings, total_minutes, created_at)
                        VALUES
                            (:id, :user_id, 'Test', 'Cook.', ARRAY[]::text[],
                             2, :minutes, NOW())
                        """
                    ),
                    {"id": uuid.uuid4(), "user_id": user_id, "minutes": bad_minutes},
                )

        valid_ids = [uuid.uuid4(), uuid.uuid4()]
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.recipes
                        (id, user_id, title, instructions, dietary_tags,
                         servings, total_minutes, created_at)
                    VALUES
                        (:id1, :user_id, 'Min', 'Cook.', ARRAY['vegan']::text[], 1, 1, NOW()),
                        (:id2, :user_id, 'Max', 'Cook.', ARRAY[]::text[], 12, 10080, NOW())
                    """
                ),
                {"id1": valid_ids[0], "id2": valid_ids[1], "user_id": user_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                    VALUES (:recipe_id, 1, 'salt', NULL)
                    """
                ),
                {"recipe_id": valid_ids[0]},
            )

        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                    VALUES (:recipe_id, 0, 'bad', '1')
                    """
                ),
                {"recipe_id": valid_ids[0]},
            )

        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM app.recipes WHERE id = :id"),
                {"id": valid_ids[0]},
            )
            remaining = connection.execute(
                text("SELECT COUNT(*) FROM app.recipe_ingredients WHERE recipe_id = :id"),
                {"id": valid_ids[0]},
            ).scalar_one()
        assert remaining == 0
    finally:
        engine.dispose()


def test_migrations_do_not_disable_existing_loggers(empty_database_url: URL) -> None:
    """GEN-09: running Alembic migrations keeps pre-existing app loggers enabled."""
    probe_logger = logging.getLogger("app.test_migration_logger_probe")
    probe_logger.disabled = False
    probe_logger.setLevel(logging.INFO)

    upgrade_database(empty_database_url)

    assert probe_logger.disabled is False
    assert probe_logger.isEnabledFor(logging.INFO) is True


def _include_name(
    name: str | None,
    type_: str,
    _parent_names: object,
) -> bool:
    if type_ == "schema":
        return name == APP_SCHEMA
    return True


def test_migrations_match_models_and_detect_drift(empty_database_url: URL) -> None:
    """GEN-09: migrations match Base.metadata, detect model drift, and ignore other schemas."""
    upgrade_database(empty_database_url)
    config = build_alembic_config(empty_database_url)

    command.check(config)

    engine = create_db_engine(database_url=empty_database_url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "target_metadata": Base.metadata,
                    "version_table_schema": APP_SCHEMA,
                    "include_schemas": True,
                    "include_name": _include_name,
                    "compare_type": True,
                    "compare_server_default": True,
                },
            )
            assert compare_metadata(context, Base.metadata) == []

            drift_metadata = MetaData(schema=APP_SCHEMA)
            Table("drift_probe", drift_metadata, Column("id", Integer, primary_key=True))
            diffs = compare_metadata(context, drift_metadata)
            assert any(isinstance(diff, tuple) and diff[0] == "add_table" for diff in diffs)

        # Tables outside schema `app` (e.g. `public` or future `auth`) must be ignored.
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE public.external_table (id integer primary key)"))

        command.check(config)
    finally:
        engine.dispose()


def test_each_test_starts_clean_and_rejects_non_test_db(db_engine: Engine) -> None:
    """GEN-09: test harness rejects non-test databases and truncates leftover app rows."""
    with pytest.raises(ValueError, match="_test"):
        resolve_test_database_url("postgresql://postgres:postgres@127.0.0.1:55432/meal_planner")

    with db_engine.begin() as connection:
        connection.execute(text(f'CREATE TABLE "{APP_SCHEMA}".cleanup_probe (id integer)'))
        connection.execute(text(f'INSERT INTO "{APP_SCHEMA}".cleanup_probe (id) VALUES (1), (2)'))

    try:
        _truncate_app_tables(db_engine)
        with db_engine.connect() as connection:
            count = connection.execute(
                text(f'SELECT COUNT(*) FROM "{APP_SCHEMA}".cleanup_probe')
            ).scalar_one()
        assert count == 0
    finally:
        with db_engine.begin() as connection:
            connection.execute(text(f'DROP TABLE IF EXISTS "{APP_SCHEMA}".cleanup_probe'))


def test_meal_plans_migration_schema_constraints_and_indexes(empty_database_url: URL) -> None:
    """PLAN-01..07, PLAN-17, GEN-09: migration adds all three tables, checks, FKs, and indexes."""
    upgrade_database(empty_database_url)
    engine = create_db_engine(database_url=empty_database_url)
    try:
        with engine.connect() as connection:
            plan_cols = {
                row[0]: (row[1], row[2], row[3])
                for row in connection.execute(
                    text(
                        """
                        SELECT column_name, data_type, character_maximum_length, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'meal_plans'
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert plan_cols == {
                "id": ("uuid", None, "NO"),
                "user_id": ("uuid", None, "NO"),
                "title": ("character varying", 200, "NO"),
                "dietary_preferences": ("ARRAY", None, "NO"),
                "servings": ("integer", None, "NO"),
                "created_at": ("timestamp with time zone", None, "NO"),
            }

            diet_udt = connection.execute(
                text(
                    """
                    SELECT udt_name
                    FROM information_schema.columns
                    WHERE table_schema = :schema
                      AND table_name = 'meal_plans'
                      AND column_name = 'dietary_preferences'
                    """
                ),
                {"schema": APP_SCHEMA},
            ).scalar_one()
            assert diet_udt == "_text"

            job_cols = {
                row[0]: (row[1], row[2], row[3])
                for row in connection.execute(
                    text(
                        """
                        SELECT column_name, data_type, character_maximum_length, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'generation_jobs'
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert job_cols == {
                "id": ("uuid", None, "NO"),
                "user_id": ("uuid", None, "NO"),
                "status": ("character varying", 20, "NO"),
                "input": ("json", None, "NO"),
                "meal_plan_id": ("uuid", None, "YES"),
                "error": ("json", None, "YES"),
                "created_at": ("timestamp with time zone", None, "NO"),
                "started_at": ("timestamp with time zone", None, "YES"),
                "finished_at": ("timestamp with time zone", None, "YES"),
            }

            entry_cols = {
                row[0]: (row[1], row[2], row[3])
                for row in connection.execute(
                    text(
                        """
                        SELECT column_name, data_type, character_maximum_length, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'meal_plan_entries'
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert entry_cols == {
                "id": ("uuid", None, "NO"),
                "meal_plan_id": ("uuid", None, "NO"),
                "day": ("integer", None, "NO"),
                "meal": ("character varying", 20, "NO"),
                "title": ("character varying", 200, "NO"),
                "description": ("text", None, "NO"),
                "recipe_id": ("uuid", None, "YES"),
            }

            indexes = {
                row[0]: row[1]
                for row in connection.execute(
                    text(
                        """
                        SELECT indexname, indexdef
                        FROM pg_indexes
                        WHERE schemaname = :schema
                          AND tablename IN ('generation_jobs', 'meal_plans', 'meal_plan_entries')
                        """
                    ),
                    {"schema": APP_SCHEMA},
                ).all()
            }
            assert "UNIQUE INDEX" in indexes["uq_generation_jobs_active_user"]
            assert "WHERE" in indexes["uq_generation_jobs_active_user"]
            assert "queued" in indexes["uq_generation_jobs_active_user"]
            assert "running" in indexes["uq_generation_jobs_active_user"]
            assert (
                "(user_id, created_at DESC, id)" in indexes["ix_meal_plans_user_id_created_at_id"]
            )
            assert "(recipe_id)" in indexes["ix_meal_plan_entries_recipe_id"]

        user_a = uuid.uuid4()
        user_b = uuid.uuid4()
        plan_id = uuid.uuid4()
        recipe_id = uuid.uuid4()
        job_id = uuid.uuid4()

        # Check constraints on meal_plans.servings
        for bad_servings in (0, 13):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO app.meal_plans
                            (id, user_id, title, dietary_preferences, servings, created_at)
                        VALUES
                            (:id, :user_id, 'Bad', ARRAY[]::text[], :servings, NOW())
                        """
                    ),
                    {"id": uuid.uuid4(), "user_id": user_a, "servings": bad_servings},
                )

        # Check constraint on generation_jobs.status
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.generation_jobs (id, user_id, status, input, created_at)
                    VALUES (:id, :user_id, 'unknown', '{}'::json, NOW())
                    """
                ),
                {"id": uuid.uuid4(), "user_id": user_a},
            )

        # Insert valid plan, recipe, and active job
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.meal_plans
                        (id, user_id, title, dietary_preferences, servings, created_at)
                    VALUES (:id, :user_id, 'Week', ARRAY['vegan']::text[], 2, NOW())
                    """
                ),
                {"id": plan_id, "user_id": user_a},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO app.recipes
                        (id, user_id, title, instructions, dietary_tags, servings, created_at)
                    VALUES (:id, :user_id, 'Soup', 'Cook.', ARRAY['vegan']::text[], 2, NOW())
                    """
                ),
                {"id": recipe_id, "user_id": user_a},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO app.generation_jobs
                        (id, user_id, status, input, meal_plan_id, created_at)
                    VALUES (:id, :user_id, 'queued', '{}'::json, :plan_id, NOW())
                    """
                ),
                {"id": job_id, "user_id": user_a, "plan_id": plan_id},
            )
            # Different user may have an active job concurrently.
            connection.execute(
                text(
                    """
                    INSERT INTO app.generation_jobs (id, user_id, status, input, created_at)
                    VALUES (:id, :user_id, 'running', '{}'::json, NOW())
                    """
                ),
                {"id": uuid.uuid4(), "user_id": user_b},
            )
            # Multiple finished jobs are allowed for the same user.
            for finished_status in ("succeeded", "failed", "succeeded"):
                connection.execute(
                    text(
                        """
                        INSERT INTO app.generation_jobs (id, user_id, status, input, created_at)
                        VALUES (:id, :user_id, :status, '{}'::json, NOW())
                        """
                    ),
                    {"id": uuid.uuid4(), "user_id": user_a, "status": finished_status},
                )

        # Partial unique index blocks a second queued or running job for user_a.
        for dup_status in ("queued", "running"):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO app.generation_jobs (id, user_id, status, input, created_at)
                        VALUES (:id, :user_id, :status, '{}'::json, NOW())
                        """
                    ),
                    {"id": uuid.uuid4(), "user_id": user_a, "status": dup_status},
                )

        # Check constraints on meal_plan_entries (day, meal)
        for bad_day in (0, 8):
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO app.meal_plan_entries
                            (id, meal_plan_id, day, meal, title, description)
                        VALUES (:id, :plan_id, :day, 'breakfast', 'T', 'D')
                        """
                    ),
                    {"id": uuid.uuid4(), "plan_id": plan_id, "day": bad_day},
                )
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.meal_plan_entries
                        (id, meal_plan_id, day, meal, title, description)
                    VALUES (:id, :plan_id, 1, 'brunch', 'T', 'D')
                    """
                ),
                {"id": uuid.uuid4(), "plan_id": plan_id},
            )

        # Valid linked entry + unique constraint on (meal_plan_id, day, meal)
        entry_id = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.meal_plan_entries
                        (id, meal_plan_id, day, meal, title, description, recipe_id)
                    VALUES (:id, :plan_id, 1, 'dinner', 'Soup', 'Warm soup.', :recipe_id)
                    """
                ),
                {"id": entry_id, "plan_id": plan_id, "recipe_id": recipe_id},
            )
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO app.meal_plan_entries
                        (id, meal_plan_id, day, meal, title, description)
                    VALUES (:id, :plan_id, 1, 'dinner', 'Dup', 'Dup.')
                    """
                ),
                {"id": uuid.uuid4(), "plan_id": plan_id},
            )

        # Linked recipe cannot be deleted (RESTRICT).
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(
                text("DELETE FROM app.recipes WHERE id = :id"),
                {"id": recipe_id},
            )

        # Deleting the plan cascades entries and sets generation_jobs.meal_plan_id to NULL.
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM app.meal_plans WHERE id = :id"),
                {"id": plan_id},
            )
            remaining_entries = connection.execute(
                text("SELECT COUNT(*) FROM app.meal_plan_entries WHERE meal_plan_id = :id"),
                {"id": plan_id},
            ).scalar_one()
            linked_plan_id = connection.execute(
                text("SELECT meal_plan_id FROM app.generation_jobs WHERE id = :id"),
                {"id": job_id},
            ).scalar_one()
            # Recipe still exists and can now be deleted.
            connection.execute(
                text("DELETE FROM app.recipes WHERE id = :id"),
                {"id": recipe_id},
            )
        assert remaining_entries == 0
        assert linked_plan_id is None
    finally:
        engine.dispose()


def test_meal_plans_migration_down_and_up_again(empty_database_url: URL) -> None:
    """GEN-09: 0003 migration cleanly upgrades, downgrades to 0002, and upgrades again."""
    upgrade_database(empty_database_url)
    engine = create_db_engine(database_url=empty_database_url)
    try:
        assert _get_current_revision(engine) == "0003_meal_plans_tables"
        downgrade_database(empty_database_url, "0002_recipes_tables")
        assert _get_current_revision(engine) == "0002_recipes_tables"
        assert _get_app_tables(engine) == ["alembic_version", "recipe_ingredients", "recipes"]

        upgrade_database(empty_database_url)
        assert _get_current_revision(engine) == "0003_meal_plans_tables"
        assert _get_app_tables(engine) == [
            "alembic_version",
            "generation_jobs",
            "meal_plan_entries",
            "meal_plans",
            "recipe_ingredients",
            "recipes",
        ]
    finally:
        engine.dispose()


def test_app_db_user_owns_and_can_use_meal_plan_tables(
    test_database_url: URL,
    tmp_path: object,
) -> None:
    """SET-02, PLAN-01..07: api's app DB user owns and can read/write all three new tables."""
    from pathlib import Path

    assert isinstance(tmp_path, Path)
    maintenance_url = test_database_url.set(database="postgres")
    db_name = f"meal_planner_plan_perm_{uuid.uuid4().hex[:8]}_test"
    app_password = f"app-plan-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-plan-{uuid.uuid4().hex[:8]}"
    key_file = tmp_path / "signing.env"

    with create_db_engine(database_url=maintenance_url).connect() as conn:
        conn.execution_options(isolation_level="AUTOCOMMIT").execute(
            text(f'CREATE DATABASE "{db_name}"')
        )

    try:
        target_url = maintenance_url.set(database=db_name)
        run_setup(
            SetupSettings(
                host=target_url.host or "127.0.0.1",
                port=target_url.port or 5432,
                database=db_name,
                admin_user=target_url.username or "postgres",
                admin_password=target_url.password or "",
                app_db_password=app_password,
                auth_db_password=auth_password,
                auth_key_file=key_file,
            )
        )
        admin_engine = create_db_engine(database_url=target_url)
        owners: dict[str, str] = {}
        try:
            with admin_engine.connect() as conn:
                owners = {
                    str(row[0]): str(row[1])
                    for row in conn.execute(
                        text(
                            """
                            SELECT c.relname, r.rolname
                            FROM pg_class c
                            JOIN pg_namespace n ON n.oid = c.relnamespace
                            JOIN pg_roles r ON r.oid = c.relowner
                            WHERE n.nspname = :schema
                              AND c.relname IN (
                                  'generation_jobs', 'meal_plans', 'meal_plan_entries'
                              )
                            """
                        ),
                        {"schema": APP_SCHEMA},
                    ).all()
                }
            assert owners == {
                "generation_jobs": "app",
                "meal_plans": "app",
                "meal_plan_entries": "app",
            }
        finally:
            admin_engine.dispose()

        app_url = target_url.set(username="app", password=app_password)
        app_engine = create_db_engine(database_url=app_url)
        try:
            user_id = uuid.uuid4()
            plan_id = uuid.uuid4()
            job_id = uuid.uuid4()
            with app_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO app.meal_plans
                            (id, user_id, title, dietary_preferences, servings, created_at)
                        VALUES (:id, :user_id, 'Week', ARRAY[]::text[], 2, NOW())
                        """
                    ),
                    {"id": plan_id, "user_id": user_id},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO app.meal_plan_entries
                            (id, meal_plan_id, day, meal, title, description)
                        VALUES (:id, :plan_id, 1, 'breakfast', 'Oats', 'Warm oats.')
                        """
                    ),
                    {"id": uuid.uuid4(), "plan_id": plan_id},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO app.generation_jobs
                            (id, user_id, status, input, meal_plan_id, created_at)
                        VALUES (:id, :user_id, 'succeeded', '{}'::json, :plan_id, NOW())
                        """
                    ),
                    {"id": job_id, "user_id": user_id, "plan_id": plan_id},
                )
                assert (
                    conn.execute(
                        text("SELECT status FROM app.generation_jobs WHERE id = :id"),
                        {"id": job_id},
                    ).scalar_one()
                    == "succeeded"
                )
        finally:
            app_engine.dispose()
    finally:
        with create_db_engine(database_url=maintenance_url).connect() as conn:
            conn.execution_options(isolation_level="AUTOCOMMIT").execute(
                text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
            )
