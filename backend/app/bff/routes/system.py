from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.bff.sessions import SessionStore
from app.shared.errors import Error
from app.shared.schemas import Health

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
    session_store.ping()
    return Health(status="ok")
