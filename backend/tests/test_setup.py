import json
import os
import stat
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import jwt
import psycopg
import pytest
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
from jwt.algorithms import ECAlgorithm
from psycopg import errors, sql
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from app.db.base import APP_SCHEMA
from app.db.migrations import build_alembic_config


def _psycopg_connect(
    url: URL,
    *,
    user: str | None = None,
    password: str | None = None,
    autocommit: bool = True,
) -> psycopg.Connection[Any]:
    return psycopg.connect(
        host=url.host or "127.0.0.1",
        port=url.port or 5432,
        dbname=url.database or "",
        user=url.username if user is None else user,
        password=url.password if password is None else password,
        autocommit=autocommit,
    )


def _setup_env(
    db_url: URL,
    *,
    app_password: str,
    auth_password: str,
    key_file: Path,
) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "DB_HOST": db_url.host or "127.0.0.1",
            "DB_PORT": str(db_url.port or 5432),
            "POSTGRES_DB": db_url.database or "",
            "POSTGRES_USER": db_url.username or "",
            "POSTGRES_PASSWORD": db_url.password or "",
            "APP_DB_PASSWORD": app_password,
            "AUTH_DB_PASSWORD": auth_password,
            "AUTH_KEY_FILE": str(key_file),
        }
    )
    return env


def _parse_signing_env(key_file: Path) -> dict[str, str]:
    raw_bytes = key_file.read_bytes()
    assert b"\r" not in raw_bytes
    parsed: dict[str, str] = {}
    for line in raw_bytes.decode("utf-8").splitlines():
        if not line:
            continue
        key, value = line.split("=", 1)
        parsed[key] = value
    return parsed


def _assert_no_secrets(text_value: str, secrets: list[str]) -> None:
    for secret in secrets:
        assert secret not in text_value


@contextmanager
def _temp_database(maintenance_url: URL, db_name: str) -> Iterator[URL]:
    with _psycopg_connect(maintenance_url) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
    try:
        yield maintenance_url.set(database=db_name)
    finally:
        with _psycopg_connect(maintenance_url) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
            )


def _current_alembic_revision(url: URL) -> str | None:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={"version_table_schema": APP_SCHEMA},
            )
            return context.get_current_revision()
    finally:
        engine.dispose()


def _expected_alembic_head(url: URL) -> str:
    head = ScriptDirectory.from_config(build_alembic_config(url)).get_current_head()
    assert head is not None
    return head


def test_setup_settings_from_env_and_secret_masking() -> None:
    """SET-04, GEN-08: setup settings validate env vars, keep password spaces, mask secrets."""
    from app.setup.settings import get_setup_settings

    admin_pw = " admin-secret "
    app_pw = " app-secret "
    auth_pw = " auth-secret "
    base_env = {
        "POSTGRES_USER": " postgres ",
        "POSTGRES_PASSWORD": admin_pw,
        "POSTGRES_DB": " meal_planner ",
        "APP_DB_PASSWORD": app_pw,
        "AUTH_DB_PASSWORD": auth_pw,
    }

    settings = get_setup_settings(base_env)
    assert settings.host == "127.0.0.1"
    assert settings.port == 5432
    assert settings.connect_timeout == 5
    assert settings.auth_key_file == Path("/auth-key/signing.env")
    assert settings.admin_user == "postgres"
    assert settings.database == "meal_planner"
    assert settings.admin_password == admin_pw
    assert settings.app_db_password == app_pw
    assert settings.auth_db_password == auth_pw

    rendered = f"{settings!r} {settings!s}"
    _assert_no_secrets(rendered, [admin_pw, app_pw, auth_pw, admin_pw.strip(), app_pw.strip()])

    for required_var in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "APP_DB_PASSWORD",
        "AUTH_DB_PASSWORD",
    ):
        missing = dict(base_env)
        missing.pop(required_var)
        with pytest.raises(ValueError, match=required_var):
            get_setup_settings(missing)

        empty = dict(base_env)
        empty[required_var] = ""
        with pytest.raises(ValueError, match=required_var):
            get_setup_settings(empty)


def test_ac_set_13_setup_is_idempotent_and_isolates_schemas(
    uninitialized_database_url: URL,
    tmp_path: Path,
) -> None:
    """AC-SET-13, SET-02, AUTH-02, GEN-08: setup runs twice safely and isolates app/auth."""
    key_file = tmp_path / "signing.env"
    app_password = f"app-pw-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-pw-{uuid.uuid4().hex[:8]}"
    admin_password = uninitialized_database_url.password or ""
    env = _setup_env(
        uninitialized_database_url,
        app_password=app_password,
        auth_password=auth_password,
        key_file=key_file,
    )
    backend_dir = Path(__file__).resolve().parents[1]

    # Run 1
    first = subprocess.run(
        [sys.executable, "-m", "app.setup"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert first.returncode == 0, first.stderr

    assert key_file.exists()
    raw_key_bytes = key_file.read_bytes()
    parsed = _parse_signing_env(key_file)
    assert set(parsed.keys()) == {"GOTRUE_JWT_KEYS", "GOTRUE_JWT_SECRET"}

    raw_keys = parsed["GOTRUE_JWT_KEYS"]
    assert raw_keys.startswith("'[") and raw_keys.endswith("]'")
    keys_list = json.loads(raw_keys[1:-1])
    assert isinstance(keys_list, list) and len(keys_list) == 1
    jwk = keys_list[0]
    assert jwk["kty"] == "EC"
    assert jwk["crv"] == "P-256"
    assert jwk["alg"] == "ES256"
    assert jwk["use"] == "sig"
    assert jwk["key_ops"] == ["sign", "verify"]
    assert isinstance(jwk["kid"], str) and jwk["kid"].strip() != ""
    for component in ("x", "y", "d"):
        assert isinstance(jwk[component], str) and jwk[component]

    private_key = ECAlgorithm.from_jwk(jwk)
    assert isinstance(private_key, EllipticCurvePrivateKey)
    token = jwt.encode({"sub": str(uuid.uuid4())}, private_key, algorithm="ES256")
    decoded = jwt.decode(token, private_key.public_key(), algorithms=["ES256"])
    assert "sub" in decoded

    jwt_secret = parsed["GOTRUE_JWT_SECRET"]
    assert len(jwt_secret) >= 32

    if sys.platform != "win32":
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o400

    first_output = first.stdout + first.stderr
    _assert_no_secrets(
        first_output,
        [
            admin_password,
            app_password,
            auth_password,
            "GOTRUE_JWT_KEYS",
            jwt_secret,
            jwk["d"],
            jwk["x"],
            jwk["y"],
        ],
    )

    # Verify schema ownership and table creation.
    with _psycopg_connect(uninitialized_database_url) as conn:
        owners = dict(
            conn.execute(
                """
                SELECT n.nspname, r.rolname
                FROM pg_namespace n
                JOIN pg_roles r ON r.oid = n.nspowner
                WHERE n.nspname IN ('app', 'auth')
                """
            ).fetchall()
        )
        assert owners == {"app": "app", "auth": "auth_service"}

        alembic_owner = conn.execute(
            """
            SELECT r.rolname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_roles r ON r.oid = c.relowner
            WHERE n.nspname = 'app' AND c.relname = 'alembic_version'
            """
        ).fetchone()
        assert alembic_owner == ("app",)

    app_url = uninitialized_database_url.set(username="app", password=app_password)
    expected_head = _expected_alembic_head(app_url)
    assert _current_alembic_revision(app_url) == expected_head

    with _psycopg_connect(
        uninitialized_database_url, user="auth_service", password=auth_password
    ) as auth_conn:
        assert auth_conn.execute("SHOW search_path").fetchone() == ("auth",)
        auth_conn.execute("CREATE TABLE probe (id integer primary key)")
        auth_conn.execute("INSERT INTO probe (id) VALUES (1)")
        assert auth_conn.execute("SELECT id FROM auth.probe").fetchone() == (1,)

        with pytest.raises(errors.InsufficientPrivilege):
            auth_conn.execute("SELECT * FROM app.alembic_version")
        with pytest.raises(errors.InsufficientPrivilege):
            auth_conn.execute("CREATE TABLE app.hack (id integer)")

    with _psycopg_connect(
        uninitialized_database_url, user="app", password=app_password
    ) as app_conn:
        assert app_conn.execute("SHOW search_path").fetchone() == ("app",)
        with pytest.raises(errors.InsufficientPrivilege):
            app_conn.execute("SELECT * FROM auth.probe")
        with pytest.raises(errors.InsufficientPrivilege):
            app_conn.execute("CREATE TABLE auth.hack (id integer)")

    # Run 2: idempotency, key file unchanged, isolation preserved.
    mtime_before = key_file.stat().st_mtime_ns
    second = subprocess.run(
        [sys.executable, "-m", "app.setup"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stderr
    assert key_file.read_bytes() == raw_key_bytes
    assert key_file.stat().st_mtime_ns == mtime_before

    second_output = second.stdout + second.stderr
    _assert_no_secrets(
        second_output,
        [
            admin_password,
            app_password,
            auth_password,
            "GOTRUE_JWT_KEYS",
            jwt_secret,
            jwk["d"],
            jwk["x"],
            jwk["y"],
        ],
    )

    assert _current_alembic_revision(app_url) == expected_head
    with (
        _psycopg_connect(uninitialized_database_url, user="app", password=app_password) as app_conn,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        app_conn.execute("SELECT * FROM auth.probe")
    with (
        _psycopg_connect(
            uninitialized_database_url, user="auth_service", password=auth_password
        ) as auth_conn,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        auth_conn.execute("SELECT * FROM app.alembic_version")


def test_setup_handles_special_characters_safely(
    test_database_url: URL,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SET-02, GEN-08: special characters in db name and passwords work and are not logged."""
    from app.setup.main import run_setup
    from app.setup.settings import SetupSettings

    maintenance_url = test_database_url.set(database="postgres")
    db_name = f"meal_planner_sp'q\"_{uuid.uuid4().hex[:6]}_test"
    app_password = "p'ss\"w;rd$1@:/% "
    auth_password = "a'th\"p;ss$2@:/% "
    key_file = tmp_path / "signing.env"

    with _temp_database(maintenance_url, db_name) as target_url:
        settings = SetupSettings(
            host=target_url.host or "127.0.0.1",
            port=target_url.port or 5432,
            database=db_name,
            admin_user=target_url.username or "postgres",
            admin_password=target_url.password or "",
            app_db_password=app_password,
            auth_db_password=auth_password,
            auth_key_file=key_file,
        )
        with caplog.at_level("DEBUG"):
            run_setup(settings)
            run_setup(settings)

        parsed = _parse_signing_env(key_file)
        jwk = json.loads(parsed["GOTRUE_JWT_KEYS"][1:-1])[0]
        _assert_no_secrets(
            caplog.text,
            [
                settings.admin_password,
                app_password,
                auth_password,
                parsed["GOTRUE_JWT_SECRET"],
                jwk["d"],
                jwk["x"],
                jwk["y"],
            ],
        )

        with _psycopg_connect(target_url, user="app", password=app_password) as app_conn:
            assert app_conn.execute("SELECT 1").fetchone() == (1,)
        with _psycopg_connect(target_url, user="auth_service", password=auth_password) as auth_conn:
            assert auth_conn.execute("SELECT 1").fetchone() == (1,)

        app_url = target_url.set(username="app", password=app_password)
        assert _current_alembic_revision(app_url) == _expected_alembic_head(app_url)


def test_ensure_signing_key_permissions_and_chown_as_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUTH-02: when running as root on POSIX, signing key gets mode 0400 and uid/gid 1000."""
    from app.setup import main as setup_main

    chmod_calls: list[tuple[Path, int]] = []
    chown_calls: list[tuple[Path, int, int]] = []

    def fake_chmod(path: Path | str, mode: int) -> None:
        chmod_calls.append((Path(path), mode))

    def fake_chown(path: Path | str, uid: int, gid: int) -> None:
        chown_calls.append((Path(path), uid, gid))

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "chmod", fake_chmod)
    monkeypatch.setattr(os, "chown", fake_chown, raising=False)

    key_file = tmp_path / "signing.env"
    created = setup_main.ensure_signing_key(key_file)
    assert created is True
    assert len(chmod_calls) == 1
    assert chmod_calls[0][1] == 0o400
    assert chmod_calls[0][0] != key_file
    assert chmod_calls[0][0].parent == key_file.parent
    assert len(chown_calls) == 1
    assert chown_calls[0][1:] == (1000, 1000)
    assert chown_calls[0][0] == chmod_calls[0][0]

    before_bytes = key_file.read_bytes()
    chmod_calls.clear()
    chown_calls.clear()

    created_again = setup_main.ensure_signing_key(key_file)
    assert created_again is False
    assert key_file.read_bytes() == before_bytes
    assert chmod_calls == []
    assert chown_calls == []
