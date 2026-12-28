import asyncio
import logging
import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.ai import AiError, RecipeGenerator
from app.api.auth import get_current_user
from app.api.daily_limit import (
    DailyLimitStore,
    RedisUnavailableError,
    daily_limit_error,
    limit_for_user,
)
from app.api.dependencies import (
    PageQuery,
    PageSizeQuery,
    get_api_settings_dep,
    get_daily_limit_store,
    get_db_session,
    get_recipe_cache,
    get_recipe_generator,
    map_ai_error,
)
from app.api.recipe_cache import RecipeCache
from app.api.recipe_photos import add_similar_photos
from app.api.recipe_search import search_inspiration_recipes
from app.api.settings import ApiSettings
from app.domain import RecipeInUseError, RecipeNotFoundError
from app.domain import delete_recipe as delete_saved_recipe
from app.domain import get_recipe as get_saved_recipe
from app.domain import list_recipes as list_saved_recipes
from app.domain import rate_recipe as rate_saved_recipe
from app.domain import remove_rating as remove_saved_rating
from app.domain import save_recipe as save_new_recipe
from app.shared.errors import AppError, Error
from app.shared.schemas import (
    GeneratedRecipes,
    GenerateRecipesRequest,
    Rating,
    RatingInput,
    Recipe,
    RecipeContent,
    RecipePage,
    User,
)

router = APIRouter(tags=["recipes"])
logger = logging.getLogger(__name__)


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
        429: {
            "model": Error,
            "description": "Daily generation limit reached (`daily_limit_reached`)",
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
    current_user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[ApiSettings, Depends(get_api_settings_dep)],
    recipe_cache: Annotated[RecipeCache, Depends(get_recipe_cache)],
    daily_limit_store: Annotated[DailyLimitStore, Depends(get_daily_limit_store)],
    generator: Annotated[RecipeGenerator, Depends(get_recipe_generator)],
) -> GeneratedRecipes:
    if settings.sample_mode:
        try:
            recipes = await generator.generate_recipes(payload)
        except AiError as exc:
            raise map_ai_error(exc) from None
        return GeneratedRecipes(recipes=recipes, inspired_by=[])

    redis_unavailable = False
    if not payload.fresh:
        try:
            cached = await asyncio.to_thread(recipe_cache.get, payload, model=settings.gemini_model)
        except RedisUnavailableError as exc:
            logger.warning(
                "Redis unavailable during recipe generation; proceeding without cache or limit "
                "(%s)",
                exc.cause_name,
            )
            redis_unavailable = True
            cached = None
        if cached is not None:
            return cached

    if not redis_unavailable:
        try:
            allowed, _key = await asyncio.to_thread(
                daily_limit_store.consume,
                current_user.id,
                limit=limit_for_user(current_user, settings),
            )
        except RedisUnavailableError as exc:
            logger.warning(
                "Redis unavailable during recipe generation; proceeding without cache or limit "
                "(%s)",
                exc.cause_name,
            )
            redis_unavailable = True
        else:
            if not allowed:
                raise daily_limit_error()

    search_started = time.monotonic()
    inspiration_recipes, inspired_by = (
        await search_inspiration_recipes(
            settings.recipe_tools_url,
            payload.ingredients,
            timeout_seconds=settings.recipe_search_timeout_seconds,
        )
        if settings.recipe_tools_url and payload.ingredients
        else ([], [])
    )
    search_seconds = time.monotonic() - search_started

    try:
        recipes = await generator.generate_recipes(payload, inspiration_recipes)
    except AiError as exc:
        raise map_ai_error(exc) from None
    # Both searches share one time limit, so a slow server adds no extra wait (MCP-06, IMG-04).
    recipes = await add_similar_photos(
        settings.recipe_tools_url,
        recipes,
        timeout_seconds=settings.recipe_search_timeout_seconds - search_seconds,
    )

    # Use inspired_by validated during search for the recipes passed to the prompt (MCP-09).
    result = GeneratedRecipes(recipes=recipes, inspired_by=inspired_by)

    if not redis_unavailable:
        try:
            await asyncio.to_thread(
                recipe_cache.set, payload, model=settings.gemini_model, result=result
            )
        except RedisUnavailableError as exc:
            logger.warning(
                "Redis unavailable while saving recipe cache entry (%s)",
                exc.cause_name,
            )

    return result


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
    session: Annotated[Session, Depends(get_db_session)],
    page: PageQuery = 1,
    page_size: PageSizeQuery = 20,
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
    session: Annotated[Session, Depends(get_db_session)],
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
    session: Annotated[Session, Depends(get_db_session)],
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
    session: Annotated[Session, Depends(get_db_session)],
) -> Response:
    try:
        delete_saved_recipe(session, user_id=current_user.id, recipe_id=recipe_id)
    except RecipeNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Recipe not found.") from None
    except RecipeInUseError:
        raise AppError(
            status_code=409,
            code="recipe_in_use",
            message="This recipe is used in a meal plan. Remove it from the plan before deleting.",
        ) from None
    return Response(status_code=204)


@router.put(
    "/api/recipes/{recipe_id}/rating",
    operation_id="rateRecipe",
    summary="Add or replace the rating of a saved recipe",
    response_model=Rating,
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
def rate_recipe(
    recipe_id: UUID,
    payload: RatingInput,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> Rating:
    try:
        return rate_saved_recipe(
            session,
            user_id=current_user.id,
            recipe_id=recipe_id,
            payload=payload,
        )
    except RecipeNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Recipe not found.") from None


@router.delete(
    "/api/recipes/{recipe_id}/rating",
    operation_id="deleteRating",
    summary="Remove a rating",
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
        422: {
            "model": Error,
            "description": "Invalid input (`validation_error`)",
        },
    },
)
def delete_rating(
    recipe_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> Response:
    try:
        remove_saved_rating(session, user_id=current_user.id, recipe_id=recipe_id)
    except RecipeNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Recipe not found.") from None
    return Response(status_code=204)
