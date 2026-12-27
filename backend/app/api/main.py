import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import DisconnectionError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.ai import RecipeGenerator
from app.api.auth import (
    PUBLIC_API_ENDPOINTS,
    AccessTokenVerifier,
    JwksKeyStore,
    require_access_token,
)
from app.api.daily_limit import DailyLimitStore, create_guard_redis_client
from app.api.queue import JobQueue, RqJobQueue
from app.api.recipe_cache import RecipeCache
from app.api.routes import (
    jobs_router,
    meal_plans_router,
    recipes_router,
    stats_router,
    system_router,
)
from app.api.settings import ApiSettings, get_api_settings
from app.db.health import DatabaseHealthProbe
from app.db.session import DatabaseRuntime
from app.shared.errors import (
    SERVICE_UNAVAILABLE_MESSAGE,
    build_error_response,
    register_error_handlers,
)
from app.shared.logging import configure_app_logging

logger = logging.getLogger(__name__)

_BEARER_SECURITY_SCHEME: dict[str, Any] = {
    "type": "http",
    "scheme": "bearer",
    "description": "An access token issued by Supabase Auth.",
}


class _CoreApiApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        # One PUBLIC_API_ENDPOINTS list drives both the runtime check and the OpenAPI document.
        schema = super().openapi()
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["bearerAuth"] = dict(
            _BEARER_SECURITY_SCHEME
        )
        schema["security"] = [{"bearerAuth": []}]
        for path, path_item in schema["paths"].items():
            for method, operation in path_item.items():
                if (method.upper(), path) in PUBLIC_API_ENDPOINTS:
                    operation["security"] = []
                else:
                    operation.pop("security", None)
        return schema


async def _handle_database_unavailable(_request: Request, exc: Exception) -> JSONResponse:
    logger.warning("Database operation unavailable (%s)", type(exc).__name__)
    return build_error_response(
        status_code=503,
        code="service_unavailable",
        message=SERVICE_UNAVAILABLE_MESSAGE,
    )


def create_app(
    *,
    settings: ApiSettings | None = None,
    clock: Callable[[], float] | None = None,
    utc_now: Callable[[], datetime] | None = None,
    recipe_generator_factory: Callable[[ApiSettings], RecipeGenerator] | None = None,
    db_engine: Engine | None = None,
    job_queue: JobQueue | None = None,
) -> FastAPI:
    resolved_settings = get_api_settings() if settings is None else settings
    health_probe = DatabaseHealthProbe(
        resolved_settings.database.url,
        timeout_seconds=resolved_settings.health_check_timeout_seconds,
    )
    db_runtime = DatabaseRuntime(resolved_settings.database, engine=db_engine)
    owns_job_queue = job_queue is None
    resolved_job_queue: JobQueue = (
        RqJobQueue(
            resolved_settings.redis_url,
            connect_timeout_seconds=resolved_settings.redis_connect_timeout_seconds,
            socket_timeout_seconds=resolved_settings.redis_socket_timeout_seconds,
        )
        if job_queue is None
        else job_queue
    )
    guard_connect_timeout = min(
        resolved_settings.redis_connect_timeout_seconds,
        resolved_settings.redis_guard_timeout_seconds,
    )
    guard_socket_timeout = min(
        resolved_settings.redis_socket_timeout_seconds,
        resolved_settings.redis_guard_timeout_seconds,
    )
    guard_redis_client = create_guard_redis_client(
        resolved_settings.redis_url,
        connect_timeout_seconds=guard_connect_timeout,
        socket_timeout_seconds=guard_socket_timeout,
    )
    recipe_cache = RecipeCache(guard_redis_client)
    daily_limit_store = DailyLimitStore(guard_redis_client, utc_now=utc_now)
    jwks_store = JwksKeyStore(
        resolved_settings.jwks_url,
        timeout_seconds=resolved_settings.jwks_timeout_seconds,
        clock=clock,
    )
    token_verifier = AccessTokenVerifier(jwks_store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            guard_redis_client.close()
            if owns_job_queue:
                resolved_job_queue.close()
            jwks_store.close()
            db_runtime.close()
            health_probe.close()

    app = _CoreApiApp(
        title="Recipe Generator and Meal Planner core API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        dependencies=[Depends(require_access_token)],
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.health_probe = health_probe
    app.state.db_runtime = db_runtime
    app.state.job_queue = resolved_job_queue
    app.state.recipe_cache = recipe_cache
    app.state.daily_limit_store = daily_limit_store
    app.state.jwks_store = jwks_store
    app.state.token_verifier = token_verifier
    app.state.recipe_generator_factory = recipe_generator_factory
    register_error_handlers(app)
    for exc_type in (
        OperationalError,
        InterfaceError,
        DisconnectionError,
        SQLAlchemyTimeoutError,
    ):
        app.add_exception_handler(exc_type, _handle_database_unavailable)
    app.include_router(system_router)
    app.include_router(recipes_router)
    app.include_router(jobs_router)
    app.include_router(meal_plans_router)
    app.include_router(stats_router)
    return app


configure_app_logging()
app = create_app()
