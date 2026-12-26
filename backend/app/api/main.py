from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import system_router
from app.api.settings import ApiSettings, get_api_settings
from app.db.session import create_health_check_engine
from app.shared.errors import register_error_handlers


def create_app(*, settings: ApiSettings | None = None) -> FastAPI:
    resolved_settings = get_api_settings() if settings is None else settings
    health_engine = create_health_check_engine(
        resolved_settings.database.url,
        timeout_seconds=resolved_settings.health_check_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            health_engine.dispose()

    app = FastAPI(
        title="Recipe Generator and Meal Planner core API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.health_engine = health_engine
    register_error_handlers(app)
    app.include_router(system_router)
    return app


app = create_app()
