from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.bff.clients import AuthClient, CoreApiClient
from app.bff.routes import system_router
from app.bff.sessions import SessionStore
from app.bff.settings import BffSettings, get_bff_settings
from app.shared.errors import register_error_handlers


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
    register_error_handlers(app)
    app.include_router(system_router)
    return app


app = create_app()
