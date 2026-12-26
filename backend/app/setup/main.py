import json
import logging
import os
import secrets
import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from jwt.exceptions import PyJWTError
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
SETUP_ADVISORY_LOCK_KEY = 0x6D65616C5F736574
_REQUIRED_ENV_KEYS = frozenset({"GOTRUE_JWT_KEYS", "GOTRUE_JWT_SECRET"})


class SetupError(Exception):
    """Expected setup failure with a message safe to show without secrets."""


def _connect_admin(settings: SetupSettings) -> psycopg.Connection[Any]:
    try:
        return psycopg.connect(
            host=settings.host,
            port=settings.port,
            dbname=settings.database,
            user=settings.admin_user,
            password=settings.admin_password,
            connect_timeout=settings.connect_timeout,
        )
    except psycopg.OperationalError as exc:
        if exc.sqlstate in {"28P01", "28000"} or "authentication failed" in str(exc).lower():
            raise SetupError(
                "Database authentication failed; check POSTGRES_USER and POSTGRES_PASSWORD."
            ) from None
        raise SetupError(
            f"Could not connect to PostgreSQL at {settings.host}:{settings.port}."
        ) from None


def setup_database(conn: psycopg.Connection[Any], settings: SetupSettings) -> None:
    """Create and isolate the auth_service and app roles and their schemas."""
    role_specs = (
        (AUTH_ROLE, AUTH_SCHEMA, settings.auth_db_password, APP_ROLE),
        (APP_ROLE, APP_SCHEMA, settings.app_db_password, AUTH_ROLE),
    )

    with conn.cursor() as cur:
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


def _unquote_env_value(raw: str) -> str:
    if raw and raw[0] in {"'", '"'}:
        if len(raw) < 2 or raw[-1] != raw[0]:
            raise ValueError("Unterminated quoted value.")
        return raw[1:-1]
    return raw


def _validate_signing_key_file(key_file: Path) -> None:
    try:
        raw_bytes = key_file.read_bytes()
    except OSError:
        raise SetupError(f"Could not read signing key file: {key_file}") from None

    try:
        values: dict[str, str] = {}
        for line in raw_bytes.decode("utf-8").splitlines():
            if not line.strip():
                continue
            key, raw_value = line.split("=", 1)
            if key in values:
                raise ValueError("Duplicate env key.")
            values[key] = _unquote_env_value(raw_value)

        if set(values.keys()) != _REQUIRED_ENV_KEYS:
            raise ValueError("Missing required env keys.")

        if not values["GOTRUE_JWT_SECRET"].strip():
            raise ValueError("Empty JWT secret.")

        keys = json.loads(values["GOTRUE_JWT_KEYS"])
        if not isinstance(keys, list) or len(keys) != 1:
            raise ValueError("Expected a single JWK.")

        jwk = keys[0]
        if not isinstance(jwk, dict):
            raise ValueError("JWK must be an object.")
        if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
            raise ValueError("JWK must be an EC P-256 key.")
        if jwk.get("alg") != "ES256" or jwk.get("use") != "sig":
            raise ValueError("JWK must have alg ES256 and use sig.")
        kid = jwk.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise ValueError("JWK must have a non-empty kid.")
        key_ops = jwk.get("key_ops")
        if not isinstance(key_ops, list) or len(key_ops) != 2 or set(key_ops) != {"sign", "verify"}:
            raise ValueError("JWK must have key_ops sign and verify.")
        d = jwk.get("d")
        if not isinstance(d, str) or not d:
            raise ValueError("JWK must include the private key component.")

        parsed = ECAlgorithm.from_jwk(jwk)
        if not isinstance(parsed, ec.EllipticCurvePrivateKey) or not isinstance(
            parsed.curve, ec.SECP256R1
        ):
            raise ValueError("JWK did not load as a P-256 private key.")
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, PyJWTError):
        raise SetupError(f"Existing signing key file is invalid: {key_file}") from None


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
    """Write an ES256 signing key env file once; validate an existing file unchanged."""
    if key_file.is_dir():
        raise SetupError(f"Signing key path is a directory: {key_file}")
    if key_file.exists():
        _validate_signing_key_file(key_file)
        logger.info("Existing signing key file is valid; leaving it unchanged.")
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
    """Prepare database roles/schemas, signing key file, and app migrations under one lock."""
    with _connect_admin(settings) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (SETUP_ADVISORY_LOCK_KEY,))
        conn.commit()
        setup_database(conn, settings)
        conn.commit()
        ensure_signing_key(settings.auth_key_file)
        upgrade_database(settings.app_url)
    logger.info("Setup complete.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)-5.5s [%(name)s] %(message)s")
    try:
        try:
            settings = get_setup_settings()
        except ValueError as exc:
            raise SetupError(str(exc)) from None
        run_setup(settings)
    except SetupError as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Setup failed with unexpected error: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
