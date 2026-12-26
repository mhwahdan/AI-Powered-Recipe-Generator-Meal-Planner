import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.auth import get_current_user
from app.api.schemas import PublicConfig
from app.api.settings import ApiSettings
from app.db.health import DatabaseHealthCheckError, DatabaseHealthProbe
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError, Error
from app.shared.schemas import Health, User

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


def _get_api_settings(request: Request) -> ApiSettings:
    settings = request.app.state.settings
    assert isinstance(settings, ApiSettings)
    return settings


def _get_health_probe(request: Request) -> DatabaseHealthProbe:
    probe = request.app.state.health_probe
    assert isinstance(probe, DatabaseHealthProbe)
    return probe


@router.get(
    "/api/health",
    operation_id="getHealth",
    summary="Check that the API and database work",
    response_model=Health,
    responses={
        503: {
            "model": Error,
            "description": "A service we depend on can't be reached (`service_unavailable`)",
        }
    },
)
def get_health(
    health_probe: Annotated[DatabaseHealthProbe, Depends(_get_health_probe)],
) -> Health:
    try:
        health_probe.check()
    except DatabaseHealthCheckError as exc:
        logger.warning("Database health check failed (%s)", exc.cause_name or type(exc).__name__)
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message=SERVICE_UNAVAILABLE_MESSAGE,
        ) from None
    return Health(status="ok")


@router.get(
    "/api/config",
    operation_id="getConfig",
    summary="Settings that clients need",
    response_model=PublicConfig,
)
def get_config(
    settings: Annotated[ApiSettings, Depends(_get_api_settings)],
) -> PublicConfig:
    return PublicConfig(sample_mode=settings.sample_mode)


@router.get(
    "/api/me",
    operation_id="getCurrentUser",
    summary="Get the user the access token belongs to",
    response_model=User,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        }
    },
)
def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    return current_user
