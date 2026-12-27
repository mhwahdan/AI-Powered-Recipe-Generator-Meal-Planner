from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI

from app.ai import RecipeGenerator
from app.api.auth import (
    PUBLIC_API_ENDPOINTS,
    AccessTokenVerifier,
    JwksKeyStore,
    require_access_token,
)
from app.api.routes import recipes_router, system_router
from app.api.settings import ApiSettings, get_api_settings
from app.db.health import DatabaseHealthProbe
from app.shared.errors import register_error_handlers
from app.shared.logging import configure_app_logging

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


def create_app(
    *,
    settings: ApiSettings | None = None,
    clock: Callable[[], float] | None = None,
    recipe_generator_factory: Callable[[ApiSettings], RecipeGenerator] | None = None,
) -> FastAPI:
    resolved_settings = get_api_settings() if settings is None else settings
    health_probe = DatabaseHealthProbe(
        resolved_settings.database.url,
        timeout_seconds=resolved_settings.health_check_timeout_seconds,
    )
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
            jwks_store.close()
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
    app.state.jwks_store = jwks_store
    app.state.token_verifier = token_verifier
    app.state.recipe_generator_factory = recipe_generator_factory
    register_error_handlers(app)
    app.include_router(system_router)
    app.include_router(recipes_router)
    return app


configure_app_logging()
app = create_app()
