import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.bff.clients import AuthClient, CoreApiClient
from app.bff.origin import OriginCheckMiddleware
from app.bff.routes import auth_router, system_router
from app.bff.sessions import SessionStore, SessionStoreError
from app.bff.settings import BffSettings, get_bff_settings
from app.shared.errors import build_error_response, register_error_handlers

logger = logging.getLogger(__name__)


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
        message="Session store is unavailable.",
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

    app = FastAPI(
        title="Web app backend-for-frontend (BFF)",
        version="0.1.0",
        docs_url="/bff/docs",
        openapi_url="/bff/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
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
    return app


app = create_app()
