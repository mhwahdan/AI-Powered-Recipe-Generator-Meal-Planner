from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.ai import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    RecipeGenerator,
    create_recipe_generator,
)
from app.api.auth import get_current_user
from app.api.settings import ApiSettings
from app.db.session import DatabaseRuntime
from app.domain import RecipeNotFoundError
from app.domain import delete_recipe as delete_saved_recipe
from app.domain import get_recipe as get_saved_recipe
from app.domain import list_recipes as list_saved_recipes
from app.domain import save_recipe as save_new_recipe
from app.shared.errors import AppError, Error
from app.shared.schemas import (
    GeneratedRecipes,
    GenerateRecipesRequest,
    Recipe,
    RecipeContent,
    RecipePage,
    User,
)

router = APIRouter(tags=["recipes"])


def _get_db_session(request: Request) -> Iterator[Session]:
    runtime = request.app.state.db_runtime
    assert isinstance(runtime, DatabaseRuntime)
    with runtime.session_scope() as session:
        yield session


def _get_recipe_generator(request: Request) -> RecipeGenerator:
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


@router.post(
    "/api/recipes/generate",
    operation_id="generateRecipes",
    summary="Generate recipes without saving them",
    response_model=GeneratedRecipes,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
        502: {
            "model": Error,
            "description": "Gemini's answer was unusable (`ai_invalid_response`)",
        },
        503: {
            "model": Error,
            "description": "Gemini is down or over its quota (`ai_unavailable`)",
        },
        504: {
            "model": Error,
            "description": "Gemini took too long (`ai_timeout`)",
        },
    },
)
async def generate_recipes(
    payload: GenerateRecipesRequest,
    generator: Annotated[RecipeGenerator, Depends(_get_recipe_generator)],
) -> GeneratedRecipes:
    error_to_raise: AppError | None = None
    recipes = None
    try:
        recipes = await generator.generate_recipes(payload)
    except AiInvalidResponseError:
        error_to_raise = AppError(
            status_code=502,
            code="ai_invalid_response",
            message="The recipe service returned an unusable answer. Please try again.",
        )
    except AiUnavailableError:
        error_to_raise = AppError(
            status_code=503,
            code="ai_unavailable",
            message="The recipe service is temporarily unavailable. Please try again.",
        )
    except AiTimeoutError:
        error_to_raise = AppError(
            status_code=504,
            code="ai_timeout",
            message="Generating recipes took too long. Please try again.",
        )

    if error_to_raise is not None:
        raise error_to_raise
    assert recipes is not None
    return GeneratedRecipes(recipes=recipes)


@router.get(
    "/api/recipes",
    operation_id="listRecipes",
    summary="List saved recipes, newest first",
    response_model=RecipePage,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
    },
)
def list_recipes(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> RecipePage:
    return list_saved_recipes(
        session,
        user_id=current_user.id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/api/recipes",
    operation_id="saveRecipe",
    summary="Save a recipe",
    status_code=201,
    response_model=Recipe,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
    },
)
def save_recipe(
    payload: RecipeContent,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
) -> Recipe:
    return save_new_recipe(session, user_id=current_user.id, content=payload)


@router.get(
    "/api/recipes/{recipe_id}",
    operation_id="getRecipe",
    summary="Get one saved recipe",
    response_model=Recipe,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
        404: {
            "model": Error,
            "description": "Missing, or belongs to someone else (`not_found`)",
        },
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
    },
)
def get_recipe(
    recipe_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
) -> Recipe:
    try:
        return get_saved_recipe(session, user_id=current_user.id, recipe_id=recipe_id)
    except RecipeNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Recipe not found.") from None


@router.delete(
    "/api/recipes/{recipe_id}",
    operation_id="deleteRecipe",
    summary="Delete a saved recipe",
    status_code=204,
    response_class=Response,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
        404: {
            "model": Error,
            "description": "Missing, or belongs to someone else (`not_found`)",
        },
        409: {
            "model": Error,
            "description": "The recipe is used in a meal plan (`recipe_in_use`)",
        },
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
    },
)
def delete_recipe(
    recipe_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
) -> Response:
    try:
        delete_saved_recipe(session, user_id=current_user.id, recipe_id=recipe_id)
    except RecipeNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Recipe not found.") from None
    return Response(status_code=204)
