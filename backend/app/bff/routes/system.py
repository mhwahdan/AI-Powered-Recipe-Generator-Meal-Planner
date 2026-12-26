import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ValidationError

from app.bff.auth import clear_session_cookie
from app.bff.clients import CoreApiClient
from app.bff.renewal import SessionEndedError, UserCoreApi, get_optional_user_core_api
from app.bff.sessions import SessionStore
from app.bff.settings import BffSettings
from app.shared.errors import AppError, Error
from app.shared.schemas import Health, User

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


class Bootstrap(BaseModel):
    user: User | None
    demo_account_enabled: bool
    sample_mode: bool


def _get_session_store(request: Request) -> SessionStore:
    store = request.app.state.session_store
    assert isinstance(store, SessionStore)
    return store


def _get_core_api_client(request: Request) -> CoreApiClient:
    client = request.app.state.core_api_client
    assert isinstance(client, CoreApiClient)
    return client


def _get_settings(request: Request) -> BffSettings:
    settings = request.app.state.settings
    assert isinstance(settings, BffSettings)
    return settings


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


@router.get(
    "/bff/bootstrap",
    operation_id="getBootstrap",
    summary="Everything the app needs when it loads",
    description="Public. The user is null when nobody is signed in.",
    response_model=Bootstrap,
)
def get_bootstrap(
    response: Response,
    core_api_client: Annotated[CoreApiClient, Depends(_get_core_api_client)],
    settings: Annotated[BffSettings, Depends(_get_settings)],
    user_core_api: Annotated[UserCoreApi | None, Depends(get_optional_user_core_api)],
) -> Bootstrap:
    config_response = core_api_client.get("/api/config")
    sample_mode = (
        config_response.data.get("sample_mode") if isinstance(config_response.data, dict) else None
    )
    if not isinstance(sample_mode, bool):
        logger.warning("Core API GET /api/config returned invalid body")
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message="Core API is unavailable.",
        )

    user: User | None
    if user_core_api is None:
        user = None
    else:
        try:
            me_response = user_core_api.get("/api/me")
        except SessionEndedError as exc:
            if exc.clear_cookie:
                clear_session_cookie(response, secure=settings.cookie_secure)
            user = None
        else:
            try:
                user = User.model_validate(me_response.data)
            except ValidationError:
                logger.warning("Core API GET /api/me returned invalid user body")
                raise AppError(
                    status_code=503,
                    code="service_unavailable",
                    message="Core API is unavailable.",
                ) from None

    return Bootstrap(
        user=user,
        demo_account_enabled=settings.demo_account_enabled,
        sample_mode=sample_mode,
    )
