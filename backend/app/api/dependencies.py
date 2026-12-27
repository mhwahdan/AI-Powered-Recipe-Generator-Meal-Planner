from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from app.db.session import DatabaseRuntime


def get_db_runtime(request: Request) -> DatabaseRuntime:
    """Return the database runtime stored on app.state."""
    runtime = request.app.state.db_runtime
    assert isinstance(runtime, DatabaseRuntime)
    return runtime


def get_db_session(request: Request) -> Iterator[Session]:
    """Yield a database session scoped to the request."""
    with get_db_runtime(request).session_scope() as session:
        yield session
