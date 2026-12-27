from collections.abc import Iterator
from typing import Annotated

from fastapi import Query, Request
from sqlalchemy.orm import Session

from app.ai import (
    AiError,
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    RecipeGenerator,
    create_recipe_generator,
)
from app.api.daily_limit import DailyLimitStore
from app.api.recipe_cache import RecipeCache
from app.api.settings import ApiSettings
from app.db.session import DatabaseRuntime
from app.shared.errors import AppError

PageQuery = Annotated[int, Query(ge=1, le=10000)]
PageSizeQuery = Annotated[int, Query(ge=1, le=100)]


def get_db_runtime(request: Request) -> DatabaseRuntime:
    """Return the database runtime stored on app.state."""
    runtime = request.app.state.db_runtime
    assert isinstance(runtime, DatabaseRuntime)
    return runtime


def get_db_session(request: Request) -> Iterator[Session]:
    """Yield a database session scoped to the request."""
    with get_db_runtime(request).session_scope() as session:
        yield session


def get_api_settings_dep(request: Request) -> ApiSettings:
    """Return the API settings stored on app.state."""
    settings = request.app.state.settings
    assert isinstance(settings, ApiSettings)
    return settings


def get_recipe_cache(request: Request) -> RecipeCache:
    """Return the recipe cache stored on app.state."""
    cache = request.app.state.recipe_cache
    assert isinstance(cache, RecipeCache)
    return cache


def get_daily_limit_store(request: Request) -> DailyLimitStore:
    """Return the daily generation limit store stored on app.state."""
    store = request.app.state.daily_limit_store
    assert isinstance(store, DailyLimitStore)
    return store


def get_recipe_generator(request: Request) -> RecipeGenerator:
    """Return the configured recipe generator (or test override)."""
    factory = request.app.state.recipe_generator_factory
    settings = request.app.state.settings
    assert isinstance(settings, ApiSettings)
    if factory is not None:
        generator: RecipeGenerator = factory(settings)
        return generator
    return create_recipe_generator(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
    )


def map_ai_error(exc: AiError) -> AppError:
    """Convert an AI-layer exception into the matching public AppError (REC-08)."""
    if isinstance(exc, AiInvalidResponseError):
        return AppError(
            status_code=502,
            code="ai_invalid_response",
            message="The recipe service returned an unusable answer. Please try again.",
        )
    if isinstance(exc, AiTimeoutError):
        return AppError(
            status_code=504,
            code="ai_timeout",
            message="Generating recipes took too long. Please try again.",
        )
    if isinstance(exc, AiUnavailableError):
        return AppError(
            status_code=503,
            code="ai_unavailable",
            message="The recipe service is temporarily unavailable. Please try again.",
        )
    return AppError(
        status_code=503,
        code="ai_unavailable",
        message="The recipe service is temporarily unavailable. Please try again.",
    )
