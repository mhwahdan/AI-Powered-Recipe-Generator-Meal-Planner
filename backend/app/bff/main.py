import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from app.bff.access import PUBLIC_BFF_ENDPOINTS, require_session
from app.bff.auth import SESSION_COOKIE_NAME
from app.bff.clients import AuthClient, CoreApiClient
from app.bff.origin import OriginCheckMiddleware
from app.bff.routes import (
    auth_router,
    meal_plans_router,
    recipes_router,
    stats_router,
    system_router,
)
from app.bff.sessions import SessionStore, SessionStoreError
from app.bff.settings import BffSettings, get_bff_settings
from app.shared.errors import (
    SERVICE_UNAVAILABLE_MESSAGE,
    build_error_response,
    register_error_handlers,
)
from app.shared.logging import configure_app_logging

logger = logging.getLogger(__name__)

_SESSION_COOKIE_SECURITY_SCHEME: dict[str, Any] = {
    "type": "apiKey",
    "in": "cookie",
    "name": SESSION_COOKIE_NAME,
}


class _BffApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        # One PUBLIC_BFF_ENDPOINTS list drives both the runtime check and the OpenAPI document.
        schema = super().openapi()
        schema.setdefault("components", {}).setdefault("securitySchemes", {})["sessionCookie"] = (
            dict(_SESSION_COOKIE_SECURITY_SCHEME)
        )
        schema["security"] = [{"sessionCookie": []}]
        for path, path_item in schema["paths"].items():
            for method, operation in path_item.items():
                if (method.upper(), path) in PUBLIC_BFF_ENDPOINTS:
                    operation["security"] = []
                else:
                    operation.pop("security", None)
        return schema


async def _handle_session_store_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, SessionStoreError)
    logger.warning(
        "Session store error on %s %s (%s)",
        request.method,
        request.url.path,
        exc.cause_name or type(exc).__name__,
    )
    return build_error_response(
        status_code=503,
        code="service_unavailable",
        message=SERVICE_UNAVAILABLE_MESSAGE,
    )


def create_app(*, settings: BffSettings | None = None) -> FastAPI:
    resolved_settings = get_bff_settings() if settings is None else settings
    session_store = SessionStore(
        resolved_settings.redis_url,
        connect_timeout_seconds=resolved_settings.redis_connect_timeout_seconds,
        socket_timeout_seconds=resolved_settings.redis_socket_timeout_seconds,
    )
    core_api_client = CoreApiClient(
        resolved_settings.api_url,
        timeout_seconds=resolved_settings.api_timeout_seconds,
    )
    auth_client = AuthClient(
        resolved_settings.auth_url,
        timeout_seconds=resolved_settings.auth_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            auth_client.close()
            core_api_client.close()
            session_store.close()

    app = _BffApp(
        title="Web app backend-for-frontend (BFF)",
        version="0.1.0",
        docs_url="/bff/docs",
        openapi_url="/bff/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        dependencies=[Depends(require_session)],
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.session_store = session_store
    app.state.core_api_client = core_api_client
    app.state.auth_client = auth_client
    app.add_middleware(OriginCheckMiddleware)
    register_error_handlers(app)
    app.add_exception_handler(SessionStoreError, _handle_session_store_error)
    app.include_router(system_router)
    app.include_router(auth_router)
    app.include_router(recipes_router)
    app.include_router(meal_plans_router)
    app.include_router(stats_router)
    return app


configure_app_logging()
app = create_app()
