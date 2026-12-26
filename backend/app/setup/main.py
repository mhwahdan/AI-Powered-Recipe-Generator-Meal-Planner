import json
import logging
import os
import secrets
import sys
import uuid
from pathlib import Path

import psycopg
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from psycopg import sql

from app.db.base import APP_SCHEMA
from app.db.migrations import upgrade_database
from app.setup.settings import SetupSettings, get_setup_settings

logger = logging.getLogger(__name__)

AUTH_ROLE = "auth_service"
AUTH_SCHEMA = "auth"
APP_ROLE = "app"
AUTH_KEY_UID = 1000
AUTH_KEY_GID = 1000
AUTH_KEY_MODE = 0o400


def setup_database(settings: SetupSettings) -> None:
    """Create and isolate the auth_service and app roles and their schemas."""
    role_specs = (
        (AUTH_ROLE, AUTH_SCHEMA, settings.auth_db_password, APP_ROLE),
        (APP_ROLE, APP_SCHEMA, settings.app_db_password, AUTH_ROLE),
    )

    with (
        psycopg.connect(
            host=settings.host,
            port=settings.port,
            dbname=settings.database,
            user=settings.admin_user,
            password=settings.admin_password,
            connect_timeout=settings.connect_timeout,
        ) as conn,
        conn.cursor() as cur,
    ):
        db_ident = sql.Identifier(settings.database)
        for role, schema, password, _other_role in role_specs:
            role_ident = sql.Identifier(role)
            schema_ident = sql.Identifier(schema)
            password_lit = sql.Literal(password)

            exists = cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            if exists is None:
                cur.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                    ).format(role_ident, password_lit)
                )
            else:
                cur.execute(
                    sql.SQL(
                        "ALTER ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
                    ).format(role_ident, password_lit)
                )

            cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(db_ident, role_ident))
            cur.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
                    schema_ident, role_ident
                )
            )
            cur.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(schema_ident, role_ident))
            cur.execute(
                sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = {}").format(
                    role_ident, db_ident, schema_ident
                )
            )

        for _role, schema, _password, other_role in role_specs:
            cur.execute(
                sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC, {}").format(
                    sql.Identifier(schema), sql.Identifier(other_role)
                )
            )

    logger.info("Configured database roles and schemas.")


def _restrict_key_file_permissions(path: Path) -> None:
    if sys.platform == "win32":
        return
    os.chmod(path, AUTH_KEY_MODE)
    if os.geteuid() == 0:
        os.chown(path, AUTH_KEY_UID, AUTH_KEY_GID)


def _build_signing_env_content() -> bytes:
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk_data = json.loads(ECAlgorithm.to_jwk(private_key))
    jwk_data.update(
        {
            "kid": str(uuid.uuid4()),
            "alg": "ES256",
            "use": "sig",
            "key_ops": ["sign", "verify"],
        }
    )
    jwt_keys = json.dumps([jwk_data], separators=(",", ":"))
    jwt_secret = secrets.token_urlsafe(32)
    return f"GOTRUE_JWT_KEYS='{jwt_keys}'\nGOTRUE_JWT_SECRET={jwt_secret}\n".encode()


def ensure_signing_key(key_file: Path) -> bool:
    """Write an ES256 signing key env file once, leaving an existing file untouched."""
    if key_file.is_dir():
        raise IsADirectoryError(f"Signing key path is a directory: {key_file}")
    if key_file.exists():
        logger.info("Signing key file already exists; leaving it unchanged.")
        return False

    key_file.parent.mkdir(parents=True, exist_ok=True)
    content = _build_signing_env_content()
    tmp_path = key_file.parent / f".{key_file.name}.{uuid.uuid4().hex}.tmp"

    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _restrict_key_file_permissions(tmp_path)
        os.replace(tmp_path, key_file)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    logger.info("Created signing key file.")
    return True


def run_setup(settings: SetupSettings) -> None:
    """Prepare database roles/schemas, signing key file, and app migrations."""
    setup_database(settings)
    ensure_signing_key(settings.auth_key_file)
    upgrade_database(settings.app_url)
    logger.info("Setup complete.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)-5.5s [%(name)s] %(message)s")
    settings = get_setup_settings()
    run_setup(settings)
