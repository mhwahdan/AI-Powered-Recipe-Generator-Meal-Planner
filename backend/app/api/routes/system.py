import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.api.schemas import PublicConfig
from app.api.settings import ApiSettings
from app.db.session import check_database_health
from app.shared.errors import AppError, Error
from app.shared.schemas import Health

logger = logging.getLogger(__name__)

router = APIRouter(tags=["system"])


def _get_api_settings(request: Request) -> ApiSettings:
    settings = request.app.state.settings
    assert isinstance(settings, ApiSettings)
    return settings


def _get_health_engine(request: Request) -> Engine:
    engine = request.app.state.health_engine
    assert isinstance(engine, Engine)
    return engine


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
    health_engine: Annotated[Engine, Depends(_get_health_engine)],
) -> Health:
    try:
        check_database_health(health_engine)
    except SQLAlchemyError as exc:
        logger.warning("Database health check failed (%s)", type(exc).__name__)
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message="Database is unavailable.",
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
