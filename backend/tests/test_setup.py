import json
import os
import stat
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import jwt
import psycopg
import pytest
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
from jwt.algorithms import ECAlgorithm
from psycopg import errors, sql
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from app.api.auth import AccessTokenVerifier, JwksKeyStore
from app.db.base import APP_SCHEMA
from app.db.migrations import build_alembic_config
from app.setup import main as setup_main
from app.setup.main import APP_ROLE, AUTH_ROLE, SetupError, ensure_signing_key, run_setup
from app.setup.settings import SetupSettings, get_setup_settings
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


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
    admin_password: str | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "DB_HOST": db_url.host or "127.0.0.1",
            "DB_PORT": str(db_url.port or 5432),
            "POSTGRES_DB": db_url.database or "",
            "POSTGRES_USER": db_url.username or "",
            "POSTGRES_PASSWORD": (
                (db_url.password or "") if admin_password is None else admin_password
            ),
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


def _drop_setup_roles(maintenance_url: URL) -> None:
    with _psycopg_connect(maintenance_url) as conn:
        for role in (APP_ROLE, AUTH_ROLE):
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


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
        _drop_setup_roles(maintenance_url)


@pytest.fixture()
def clean_setup_database_url(test_database_url: URL) -> Iterator[URL]:
    """Create a fresh empty database and remove both it and setup roles afterwards."""
    maintenance_url = test_database_url.set(database="postgres")
    db_name = f"meal_planner_setup_{uuid.uuid4().hex[:8]}_test"
    with _temp_database(maintenance_url, db_name) as target_url:
        yield target_url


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


def _make_valid_jwk(**overrides: Any) -> dict[str, Any]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk: dict[str, Any] = json.loads(ECAlgorithm.to_jwk(private_key))
    jwk.update(
        {
            "kid": str(uuid.uuid4()),
            "alg": "ES256",
            "use": "sig",
            "key_ops": ["sign", "verify"],
        }
    )
    jwk.update(overrides)
    return jwk


def _format_signing_env(keys_payload: object, secret: str = "s" * 40) -> bytes:
    keys_json = json.dumps(keys_payload, separators=(",", ":"))
    return f"GOTRUE_JWT_KEYS='{keys_json}'\nGOTRUE_JWT_SECRET={secret}\n".encode()


def _run_setup_cli(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    backend_dir = Path(__file__).resolve().parents[1]
    return subprocess.run(
        [sys.executable, "-m", "app.setup"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_setup_settings_from_env_and_secret_masking() -> None:
    """SET-04, GEN-08: setup settings validate env vars, keep password spaces, mask secrets."""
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

    bad_port = dict(base_env, DB_PORT="secret-not-a-port")
    with pytest.raises(ValueError, match="DB_PORT") as port_exc:
        get_setup_settings(bad_port)
    assert "secret-not-a-port" not in str(port_exc.value)

    bad_timeout = dict(base_env, DB_CONNECT_TIMEOUT="secret-not-a-timeout")
    with pytest.raises(ValueError, match="DB_CONNECT_TIMEOUT") as timeout_exc:
        get_setup_settings(bad_timeout)
    assert "secret-not-a-timeout" not in str(timeout_exc.value)


def test_ac_set_13_setup_is_idempotent_and_isolates_schemas(
    clean_setup_database_url: URL,
    tmp_path: Path,
) -> None:
    """AC-SET-13, SET-02, AUTH-02, GEN-08: setup runs twice safely and isolates app/auth."""
    key_file = tmp_path / "signing.env"
    app_password = f"app-pw-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-pw-{uuid.uuid4().hex[:8]}"
    admin_password = clean_setup_database_url.password or ""
    env = _setup_env(
        clean_setup_database_url,
        app_password=app_password,
        auth_password=auth_password,
        key_file=key_file,
    )

    first = _run_setup_cli(env)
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

    _assert_no_secrets(
        first.stdout + first.stderr,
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

    with _psycopg_connect(clean_setup_database_url) as conn:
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

    app_url = clean_setup_database_url.set(username="app", password=app_password)
    expected_head = _expected_alembic_head(app_url)
    assert _current_alembic_revision(app_url) == expected_head

    with _psycopg_connect(
        clean_setup_database_url, user="auth_service", password=auth_password
    ) as auth_conn:
        assert auth_conn.execute("SHOW search_path").fetchone() == ("auth",)
        auth_conn.execute("CREATE TABLE probe (id integer primary key)")
        auth_conn.execute("INSERT INTO probe (id) VALUES (1)")
        assert auth_conn.execute("SELECT id FROM auth.probe").fetchone() == (1,)

        with pytest.raises(errors.InsufficientPrivilege):
            auth_conn.execute("SELECT * FROM app.alembic_version")
        with pytest.raises(errors.InsufficientPrivilege):
            auth_conn.execute("CREATE TABLE app.hack (id integer)")

    with _psycopg_connect(clean_setup_database_url, user="app", password=app_password) as app_conn:
        assert app_conn.execute("SHOW search_path").fetchone() == ("app",)
        with pytest.raises(errors.InsufficientPrivilege):
            app_conn.execute("SELECT * FROM auth.probe")
        with pytest.raises(errors.InsufficientPrivilege):
            app_conn.execute("CREATE TABLE auth.hack (id integer)")

    mtime_before = key_file.stat().st_mtime_ns
    second = _run_setup_cli(env)
    assert second.returncode == 0, second.stderr
    assert key_file.read_bytes() == raw_key_bytes
    assert key_file.stat().st_mtime_ns == mtime_before

    _assert_no_secrets(
        second.stdout + second.stderr,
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
        _psycopg_connect(clean_setup_database_url, user="app", password=app_password) as app_conn,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        app_conn.execute("SELECT * FROM auth.probe")
    with (
        _psycopg_connect(
            clean_setup_database_url, user="auth_service", password=auth_password
        ) as auth_conn,
        pytest.raises(errors.InsufficientPrivilege),
    ):
        auth_conn.execute("SELECT * FROM app.alembic_version")


def test_concurrent_setup_runs_all_succeed_with_one_key(
    clean_setup_database_url: URL,
    tmp_path: Path,
) -> None:
    """SET-02, AUTH-02: simultaneous setup runs serialize via advisory lock and keep one key."""
    key_file = tmp_path / "signing.env"
    app_password = f"app-conc-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-conc-{uuid.uuid4().hex[:8]}"
    admin_password = clean_setup_database_url.password or ""
    env = _setup_env(
        clean_setup_database_url,
        app_password=app_password,
        auth_password=auth_password,
        key_file=key_file,
    )

    worker_count = 4
    barrier = threading.Barrier(worker_count)

    def _run_one(_idx: int) -> subprocess.CompletedProcess[str]:
        barrier.wait(timeout=5.0)
        return _run_setup_cli(env)

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        results = list(pool.map(_run_one, range(worker_count)))

    assert key_file.exists()
    parsed = _parse_signing_env(key_file)
    jwk = json.loads(parsed["GOTRUE_JWT_KEYS"][1:-1])[0]
    secrets_to_hide = [
        admin_password,
        app_password,
        auth_password,
        "GOTRUE_JWT_KEYS",
        parsed["GOTRUE_JWT_SECRET"],
        jwk["d"],
        jwk["x"],
        jwk["y"],
    ]

    for result in results:
        assert result.returncode == 0, result.stderr
        _assert_no_secrets(result.stdout + result.stderr, secrets_to_hide)

    with _psycopg_connect(clean_setup_database_url, user="app", password=app_password) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    with _psycopg_connect(
        clean_setup_database_url, user="auth_service", password=auth_password
    ) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)

    app_url = clean_setup_database_url.set(username="app", password=app_password)
    assert _current_alembic_revision(app_url) == _expected_alembic_head(app_url)


def test_setup_updates_changed_passwords(
    clean_setup_database_url: URL,
    tmp_path: Path,
) -> None:
    """SET-02: re-running setup applies changed passwords while keeping the signing key."""
    key_file = tmp_path / "signing.env"
    old_app_pw = f"old-app-{uuid.uuid4().hex[:8]}"
    old_auth_pw = f"old-auth-{uuid.uuid4().hex[:8]}"
    new_app_pw = f"new-app-{uuid.uuid4().hex[:8]}"
    new_auth_pw = f"new-auth-{uuid.uuid4().hex[:8]}"

    first = _run_setup_cli(
        _setup_env(
            clean_setup_database_url,
            app_password=old_app_pw,
            auth_password=old_auth_pw,
            key_file=key_file,
        )
    )
    assert first.returncode == 0, first.stderr
    key_bytes_before = key_file.read_bytes()

    with _psycopg_connect(clean_setup_database_url, user="app", password=old_app_pw) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    with _psycopg_connect(
        clean_setup_database_url, user="auth_service", password=old_auth_pw
    ) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)

    second = _run_setup_cli(
        _setup_env(
            clean_setup_database_url,
            app_password=new_app_pw,
            auth_password=new_auth_pw,
            key_file=key_file,
        )
    )
    assert second.returncode == 0, second.stderr
    assert key_file.read_bytes() == key_bytes_before

    with _psycopg_connect(clean_setup_database_url, user="app", password=new_app_pw) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    with _psycopg_connect(
        clean_setup_database_url, user="auth_service", password=new_auth_pw
    ) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)

    with pytest.raises(psycopg.OperationalError):
        _psycopg_connect(clean_setup_database_url, user="app", password=old_app_pw)
    with pytest.raises(psycopg.OperationalError):
        _psycopg_connect(clean_setup_database_url, user="auth_service", password=old_auth_pw)


def test_setup_handles_special_characters_safely(
    test_database_url: URL,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SET-02, GEN-08: special characters in db name and passwords work and are not logged."""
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


@pytest.mark.parametrize(
    ("case_name", "content", "sentinel"),
    [
        ("empty", b"", ""),
        ("garbage", b"not-valid-sentinel-content\n", "not-valid-sentinel-content"),
        ("bad_utf8", b"\xff\xfe\x00bad", ""),
        (
            "truncated_keys",
            b'GOTRUE_JWT_KEYS=\'[{"kid":"secret-kid-trunc"\nGOTRUE_JWT_SECRET=secret-trunc\n',
            "secret-kid-trunc",
        ),
        (
            "missing_secret",
            f"GOTRUE_JWT_KEYS='{json.dumps([_make_valid_jwk(kid='secret-kid-nosec')])}'\n".encode(),
            "secret-kid-nosec",
        ),
        (
            "empty_secret",
            _format_signing_env([_make_valid_jwk(kid="secret-kid-empsec")], secret=""),
            "secret-kid-empsec",
        ),
        (
            "non_list_json",
            _format_signing_env(_make_valid_jwk(kid="secret-kid-obj")),
            "secret-kid-obj",
        ),
        (
            "empty_key_list",
            _format_signing_env([], secret="secret-empty-list"),
            "secret-empty-list",
        ),
        (
            "two_keys",
            _format_signing_env(
                [_make_valid_jwk(kid="secret-kid-one"), _make_valid_jwk(kid="secret-kid-two")]
            ),
            "secret-kid-one",
        ),
        (
            "public_only_jwk",
            _format_signing_env(
                [{k: v for k, v in _make_valid_jwk(kid="secret-kid-pub").items() if k != "d"}]
            ),
            "secret-kid-pub",
        ),
        (
            "wrong_curve_p384",
            _format_signing_env(
                [
                    {
                        **json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP384R1()))),
                        "kid": "secret-kid-p384",
                        "alg": "ES256",
                        "use": "sig",
                        "key_ops": ["sign", "verify"],
                    }
                ]
            ),
            "secret-kid-p384",
        ),
        (
            "wrong_alg",
            _format_signing_env([_make_valid_jwk(kid="secret-kid-alg", alg="HS256")]),
            "secret-kid-alg",
        ),
        (
            "wrong_use",
            _format_signing_env([_make_valid_jwk(kid="secret-kid-use", use="enc")]),
            "secret-kid-use",
        ),
        (
            "blank_kid",
            _format_signing_env([_make_valid_jwk(kid="   ")], secret="secret-blank-kid"),
            "secret-blank-kid",
        ),
        (
            "key_ops_verify_only",
            _format_signing_env([_make_valid_jwk(kid="secret-kid-vonly", key_ops=["verify"])]),
            "secret-kid-vonly",
        ),
        (
            "key_ops_sign_only",
            _format_signing_env([_make_valid_jwk(kid="secret-kid-sonly", key_ops=["sign"])]),
            "secret-kid-sonly",
        ),
    ],
)
def test_ensure_signing_key_rejects_broken_existing_files(
    tmp_path: Path,
    case_name: str,
    content: bytes,
    sentinel: str,
) -> None:
    """AUTH-02, GEN-08: invalid existing key files raise SetupError and are never overwritten."""
    key_file = tmp_path / "signing.env"
    key_file.write_bytes(content)

    with pytest.raises(SetupError) as exc_info:
        ensure_signing_key(key_file)

    message = str(exc_info.value)
    assert str(key_file) in message, case_name
    if sentinel:
        assert sentinel not in message, case_name
    assert key_file.read_bytes() == content, case_name


def test_ensure_signing_key_rejects_directory(tmp_path: Path) -> None:
    """AUTH-02: a directory at AUTH_KEY_FILE fails cleanly with SetupError."""
    key_dir = tmp_path / "signing.env"
    key_dir.mkdir()

    with pytest.raises(SetupError) as exc_info:
        ensure_signing_key(key_dir)

    assert str(key_dir) in str(exc_info.value)


def test_cli_rejects_broken_key_file_without_traceback_or_contents(
    clean_setup_database_url: URL,
    tmp_path: Path,
) -> None:
    """AUTH-02, GEN-08: CLI exits 1 with one clean line naming the path and hiding contents."""
    key_file = tmp_path / "signing.env"
    sentinel = "broken-key-sentinel-value"
    content = f"GOTRUE_JWT_KEYS='[{sentinel}'\n".encode()
    key_file.write_bytes(content)

    app_password = f"app-pw-{uuid.uuid4().hex[:8]}"
    auth_password = f"auth-pw-{uuid.uuid4().hex[:8]}"
    result = _run_setup_cli(
        _setup_env(
            clean_setup_database_url,
            app_password=app_password,
            auth_password=auth_password,
            key_file=key_file,
        )
    )

    assert result.returncode == 1
    assert key_file.read_bytes() == content
    error_lines = [line for line in result.stderr.splitlines() if line.startswith("Setup failed")]
    assert len(error_lines) == 1
    assert str(key_file) in error_lines[0]
    _assert_no_secrets(
        result.stdout + result.stderr,
        [sentinel, "Traceback", app_password, auth_password],
    )


def test_cli_clean_errors_for_wrong_admin_password_unreachable_db_missing_env_and_unexpected(
    test_database_url: URL,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SET-02, GEN-08: CLI exits 1 with one clear line and no traceback or secrets."""
    key_file = tmp_path / "signing.env"
    app_password = "cli-app-password-probe"
    auth_password = "cli-auth-password-probe"
    wrong_admin_pw = "wrong-admin-password-probe"

    # Wrong administrator password against real PostgreSQL.
    wrong_pw_result = _run_setup_cli(
        _setup_env(
            test_database_url,
            app_password=app_password,
            auth_password=auth_password,
            key_file=key_file,
            admin_password=wrong_admin_pw,
        )
    )
    assert wrong_pw_result.returncode == 1
    wrong_lines = [line for line in wrong_pw_result.stderr.splitlines() if line.strip()]
    assert len(wrong_lines) == 1
    assert "authentication failed" in wrong_lines[0].lower()
    _assert_no_secrets(
        wrong_pw_result.stdout + wrong_pw_result.stderr,
        [wrong_admin_pw, app_password, auth_password, "Traceback"],
    )

    # Unreachable PostgreSQL.
    unreachable_url = test_database_url.set(port=get_closed_local_port())
    unreachable_result = _run_setup_cli(
        _setup_env(
            unreachable_url,
            app_password=app_password,
            auth_password=auth_password,
            key_file=key_file,
        )
    )
    assert unreachable_result.returncode == 1
    unreachable_lines = [line for line in unreachable_result.stderr.splitlines() if line.strip()]
    assert len(unreachable_lines) == 1
    assert "Could not connect" in unreachable_lines[0]
    _assert_no_secrets(
        unreachable_result.stdout + unreachable_result.stderr,
        [test_database_url.password or "", app_password, auth_password, "Traceback"],
    )

    # Missing required environment variable.
    missing_env = _setup_env(
        test_database_url,
        app_password=app_password,
        auth_password=auth_password,
        key_file=key_file,
    )
    missing_env.pop("APP_DB_PASSWORD")
    missing_result = _run_setup_cli(missing_env)
    assert missing_result.returncode == 1
    missing_lines = [line for line in missing_result.stderr.splitlines() if line.strip()]
    assert len(missing_lines) == 1
    assert "APP_DB_PASSWORD" in missing_lines[0]
    _assert_no_secrets(
        missing_result.stdout + missing_result.stderr,
        [test_database_url.password or "", auth_password, "Traceback"],
    )

    # Unexpected exception prints only its type name.
    secret_sql = "CREATE ROLE app PASSWORD 'secret-sql-pw'"
    monkeypatch.setenv("POSTGRES_DB", "meal_planner_test")
    monkeypatch.setenv("POSTGRES_USER", "postgres")
    monkeypatch.setenv("POSTGRES_PASSWORD", "admin-pw")
    monkeypatch.setenv("APP_DB_PASSWORD", app_password)
    monkeypatch.setenv("AUTH_DB_PASSWORD", auth_password)
    monkeypatch.setattr(
        setup_main, "run_setup", lambda _s: (_ for _ in ()).throw(RuntimeError(secret_sql))
    )

    with pytest.raises(SystemExit) as exc_info:
        setup_main.main()
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    err_lines = [line for line in captured.err.splitlines() if line.strip()]
    assert len(err_lines) == 1
    assert "RuntimeError" in err_lines[0]
    _assert_no_secrets(
        captured.out + captured.err,
        ["secret-sql-pw", "CREATE ROLE", "Traceback", app_password, auth_password],
    )


def test_generated_signing_key_accepted_by_core_api_verifier(tmp_path: Path) -> None:
    """AUTH-02, API-01, API-02: core API verifier accepts a token signed by the generated key."""
    key_file = tmp_path / "signing.env"
    assert ensure_signing_key(key_file) is True

    parsed = _parse_signing_env(key_file)
    private_jwk = json.loads(parsed["GOTRUE_JWT_KEYS"][1:-1])[0]
    public_jwk = {k: v for k, v in private_jwk.items() if k != "d"}
    public_jwk["key_ops"] = ["verify"]

    private_key = ECAlgorithm.from_jwk(private_jwk)
    assert isinstance(private_key, EllipticCurvePrivateKey)

    user_id = str(uuid.uuid4())
    email = "setup-key@example.com"
    token = jwt.encode(
        valid_claims(sub=user_id, email=email),
        private_key,
        algorithm="ES256",
        headers={"kid": private_jwk["kid"]},
    )

    with fake_jwks_server([public_jwk]) as jwks:
        key_store = JwksKeyStore(f"{jwks.url}/.well-known/jwks.json", timeout_seconds=3.0)
        try:
            verifier = AccessTokenVerifier(key_store)
            user = verifier.verify(token)
        finally:
            key_store.close()

    assert str(user.id) == user_id
    assert user.email == email


def test_ensure_signing_key_permissions_and_chown_as_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUTH-02: when running as root on POSIX, signing key gets mode 0400 and uid/gid 1000."""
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
