from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI

from app.api.auth import (
    PUBLIC_API_ENDPOINTS,
    AccessTokenVerifier,
    JwksKeyStore,
    require_access_token,
)
from app.api.routes import system_router
from app.api.settings import ApiSettings, get_api_settings
from app.db.health import DatabaseHealthProbe
from app.shared.errors import register_error_handlers

_BEARER_SECURITY_SCHEME: dict[str, Any] = {
    "type": "http",
    "scheme": "bearer",
    "description": "An access token issued by Supabase Auth.",
}


class _CoreApiApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        schema = super().openapi()
        components = schema.setdefault("components", {})
        if isinstance(components, dict):
            security_schemes = components.setdefault("securitySchemes", {})
            if isinstance(security_schemes, dict):
                security_schemes["bearerAuth"] = dict(_BEARER_SECURITY_SCHEME)
        schema["security"] = [{"bearerAuth": []}]
        paths = schema.get("paths")
        if isinstance(paths, dict):
            for path, path_item in paths.items():
                if not isinstance(path_item, dict):
                    continue
                for method, operation in path_item.items():
                    if not isinstance(operation, dict):
                        continue
                    if (method.upper(), path) in PUBLIC_API_ENDPOINTS:
                        operation["security"] = []
                    else:
                        operation.pop("security", None)
        return schema


def create_app(
    *,
    settings: ApiSettings | None = None,
    clock: Callable[[], float] | None = None,
) -> FastAPI:
    resolved_settings = get_api_settings() if settings is None else settings
    health_probe = DatabaseHealthProbe(
        resolved_settings.database.url,
        timeout_seconds=resolved_settings.health_check_timeout_seconds,
    )
    jwks_store = JwksKeyStore(
        resolved_settings.jwks_url,
        timeout_seconds=resolved_settings.jwks_timeout_seconds,
        cache_ttl_seconds=resolved_settings.jwks_cache_ttl_seconds,
        min_refresh_interval_seconds=resolved_settings.jwks_min_refresh_interval_seconds,
        clock=clock,
    )
    token_verifier = AccessTokenVerifier(
        jwks_store,
        issuer=resolved_settings.jwt_issuer,
        audience=resolved_settings.jwt_audience,
    )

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
    register_error_handlers(app)
    app.include_router(system_router)
    return app


app = create_app()
