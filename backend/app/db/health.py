import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg import conninfo, generators, pq
from sqlalchemy.engine import URL

from app.db.settings import normalize_database_url

_DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS = 2.0


class DatabaseHealthCheckError(Exception):
    """Raised when a database readiness probe fails or times out."""

    def __init__(self, message: str, *, cause_name: str | None = None) -> None:
        super().__init__(message)
        self.cause_name = cause_name


@dataclass
class _InFlightProbe:
    deadline: float
    done: threading.Event = field(default_factory=threading.Event)
    error: Exception | None = None


def _build_psycopg_connect_kwargs(url: URL, *, timeout_seconds: float) -> dict[str, Any]:
    resolved_url = normalize_database_url(url)
    kwargs: dict[str, Any] = {}
    for key, value in resolved_url.query.items():
        if key in {"connect_timeout", "options"}:
            continue
        kwargs[key] = value[-1] if isinstance(value, tuple) else value

    if resolved_url.host is not None:
        kwargs["host"] = resolved_url.host
    if resolved_url.port is not None:
        kwargs["port"] = resolved_url.port
    if resolved_url.database is not None:
        kwargs["dbname"] = resolved_url.database
    if resolved_url.username is not None:
        kwargs["user"] = resolved_url.username
    if resolved_url.password is not None:
        kwargs["password"] = resolved_url.password

    existing_options = resolved_url.query.get("options")
    statement_timeout_ms = max(1, round(timeout_seconds * 1000))
    timeout_option = f"-c statement_timeout={statement_timeout_ms}"
    if isinstance(existing_options, tuple):
        option_parts = [*existing_options, timeout_option]
    elif existing_options:
        option_parts = [existing_options, timeout_option]
    else:
        option_parts = [timeout_option]

    kwargs["connect_timeout"] = max(1, math.ceil(timeout_seconds))
    kwargs["options"] = " ".join(option_parts)
    return kwargs


def _probe_postgres_once(
    url: URL,
    *,
    timeout_seconds: float,
    deadline: float,
) -> None:
    dsn = conninfo.make_conninfo(
        "",
        **_build_psycopg_connect_kwargs(url, timeout_seconds=timeout_seconds),
    )
    conn: psycopg.Connection[Any] | None = None
    try:
        conn = psycopg.connect(dsn, autocommit=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            conn.pgconn.finish()
            raise DatabaseHealthCheckError(
                "Database health check timed out.",
                cause_name="TimeoutError",
            )
        conn.pgconn.send_query(b"SELECT 1")
        results = conn.wait(generators.execute(conn.pgconn), timeout=remaining)
        if not results or results[-1].status != pq.ExecStatus.TUPLES_OK:
            raise DatabaseHealthCheckError(
                "Database health check returned an unexpected result.",
                cause_name="UnexpectedResult",
            )
    except DatabaseHealthCheckError:
        raise
    except (psycopg.Error, OSError) as exc:
        if conn is not None:
            conn.pgconn.finish()
        raise DatabaseHealthCheckError(
            "Database health check failed.",
            cause_name=type(exc).__name__,
        ) from None
    finally:
        if conn is not None:
            conn.close()


class DatabaseHealthProbe:
    """Single-flight, client-side time-bounded PostgreSQL readiness probe."""

    def __init__(
        self,
        database_url: str | URL,
        *,
        timeout_seconds: float = _DEFAULT_HEALTH_CHECK_TIMEOUT_SECONDS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError(f"timeout_seconds must be positive, got {timeout_seconds}.")
        self._url = normalize_database_url(database_url)
        self._timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._in_flight: _InFlightProbe | None = None

    def __repr__(self) -> str:
        redacted = self._url.render_as_string(hide_password=True)
        return f"DatabaseHealthProbe(url={redacted!r}, timeout_seconds={self._timeout_seconds!r})"

    def check(self) -> None:
        """Run or await the single in-flight probe, failing fast past the deadline."""
        with self._lock:
            now = time.monotonic()
            if self._in_flight is None:
                attempt = _InFlightProbe(deadline=now + self._timeout_seconds)
                self._in_flight = attempt
                thread = threading.Thread(
                    target=self._run_probe,
                    args=(attempt,),
                    name="db-health-probe",
                    daemon=True,
                )
                try:
                    thread.start()
                except BaseException:
                    self._in_flight = None
                    raise
            else:
                attempt = self._in_flight
                if attempt.deadline - now <= 0:
                    raise DatabaseHealthCheckError(
                        "Database health check timed out.",
                        cause_name="TimeoutError",
                    )

        remaining = attempt.deadline - time.monotonic()
        if remaining <= 0 or not attempt.done.wait(timeout=remaining):
            raise DatabaseHealthCheckError(
                "Database health check timed out.",
                cause_name="TimeoutError",
            )
        if attempt.error is not None:
            raise attempt.error

    def _run_probe(self, attempt: _InFlightProbe) -> None:
        try:
            _probe_postgres_once(
                self._url,
                timeout_seconds=self._timeout_seconds,
                deadline=attempt.deadline,
            )
        except Exception as exc:
            attempt.error = exc
        finally:
            with self._lock:
                if self._in_flight is attempt:
                    self._in_flight = None
            attempt.done.set()

    def close(self) -> None:
        """Non-blocking close so a stuck daemon probe never delays shutdown."""
        return None
