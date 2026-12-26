import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.bff.sessions import SessionStore, SessionStoreError
from app.shared.errors import AppError, Error
from app.shared.schemas import Health

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


def _get_session_store(request: Request) -> SessionStore:
    store = request.app.state.session_store
    assert isinstance(store, SessionStore)
    return store


@router.get(
    "/bff/health",
    operation_id="getBffHealth",
    summary="Check that the BFF and Redis work",
    response_model=Health,
    responses={
        503: {
            "model": Error,
            "description": "Redis can't be reached (`service_unavailable`)",
        }
    },
)
def get_bff_health(
    session_store: Annotated[SessionStore, Depends(_get_session_store)],
) -> Health:
    try:
        session_store.ping()
    except SessionStoreError as exc:
        logger.warning("Redis health check failed (%s)", exc.cause_name or type(exc).__name__)
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message="Redis is unavailable.",
        ) from None
    return Health(status="ok")
