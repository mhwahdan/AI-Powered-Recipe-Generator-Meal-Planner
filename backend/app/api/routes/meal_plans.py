import asyncio
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.ai import AiError, RecipeGenerator
from app.api.auth import get_current_user
from app.api.daily_limit import (
    DailyLimitReachedError,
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
    get_db_runtime,
    get_db_session,
    get_recipe_generator,
    map_ai_error,
)
from app.api.recipe_photos import add_similar_photos
from app.api.settings import ApiSettings
from app.db.session import DatabaseRuntime
from app.domain import (
    MealPlanEntryNotFoundError,
    MealPlanNotFoundError,
    create_or_get_entry_recipe,
)
from app.domain import delete_meal_plan as delete_saved_meal_plan
from app.domain import get_meal_plan as get_saved_meal_plan
from app.domain import list_meal_plans as list_saved_meal_plans
from app.domain import unlink_entry_recipe as unlink_meal_entry_recipe
from app.shared.errors import AppError, Error
from app.shared.schemas import MealPlan, MealPlanPage, Recipe, RecipeContent, User

router = APIRouter(tags=["meal-plans"])
logger = logging.getLogger(__name__)


@router.get(
    "/api/meal-plans",
    operation_id="listMealPlans",
    summary="List saved meal plans, newest first",
    response_model=MealPlanPage,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def list_meal_plans(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
    page: PageQuery = 1,
    page_size: PageSizeQuery = 20,
) -> MealPlanPage:
    return list_saved_meal_plans(
        session,
        user_id=current_user.id,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/meal-plans/{plan_id}",
    operation_id="getMealPlan",
    summary="Get one meal plan with its meals",
    response_model=MealPlan,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def get_meal_plan(
    plan_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> MealPlan:
    try:
        return get_saved_meal_plan(session, user_id=current_user.id, plan_id=plan_id)
    except MealPlanNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Meal plan not found.") from None


@router.delete(
    "/api/meal-plans/{plan_id}",
    operation_id="deleteMealPlan",
    summary="Delete a meal plan",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def delete_meal_plan(
    plan_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> Response:
    try:
        delete_saved_meal_plan(session, user_id=current_user.id, plan_id=plan_id)
    except MealPlanNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Meal plan not found.") from None
    return Response(status_code=204)


@router.post(
    "/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    operation_id="createEntryRecipe",
    summary="Generate and save the full recipe for a planned meal",
    response_model=Recipe,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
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
        504: {"model": Error, "description": "Gemini took too long (`ai_timeout`)"},
    },
)
async def create_entry_recipe(
    plan_id: UUID,
    entry_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db_runtime: Annotated[DatabaseRuntime, Depends(get_db_runtime)],
    settings: Annotated[ApiSettings, Depends(get_api_settings_dep)],
    daily_limit_store: Annotated[DailyLimitStore, Depends(get_daily_limit_store)],
    generator: Annotated[RecipeGenerator, Depends(get_recipe_generator)],
) -> Recipe:
    async def _before_generate() -> None:
        try:
            allowed, _key = await asyncio.to_thread(
                daily_limit_store.consume,
                current_user.id,
                limit=limit_for_user(current_user, settings),
            )
        except RedisUnavailableError as exc:
            logger.warning(
                "Redis unavailable during meal recipe limit check; proceeding without limit (%s)",
                exc.cause_name,
            )
            return
        if not allowed:
            raise DailyLimitReachedError()

    async def _add_photo(recipe: RecipeContent) -> RecipeContent:
        recipes = await add_similar_photos(
            settings.recipe_tools_url,
            [recipe],
            timeout_seconds=settings.recipe_search_timeout_seconds,
        )
        return recipes[0]

    try:
        return await create_or_get_entry_recipe(
            db_runtime=db_runtime,
            recipe_generator=generator,
            user_id=current_user.id,
            plan_id=plan_id,
            entry_id=entry_id,
            before_generate=None if settings.sample_mode else _before_generate,
            add_photo=None if settings.sample_mode else _add_photo,
        )
    except DailyLimitReachedError:
        raise daily_limit_error() from None
    except MealPlanEntryNotFoundError:
        raise AppError(
            status_code=404,
            code="not_found",
            message="Meal plan entry not found.",
        ) from None
    except AiError as exc:
        raise map_ai_error(exc) from None


@router.delete(
    "/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    operation_id="unlinkEntryRecipe",
    summary="Remove a recipe from a planned meal",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def unlink_entry_recipe(
    plan_id: UUID,
    entry_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> Response:
    try:
        unlink_meal_entry_recipe(
            session,
            user_id=current_user.id,
            plan_id=plan_id,
            entry_id=entry_id,
        )
    except MealPlanEntryNotFoundError:
        raise AppError(
            status_code=404,
            code="not_found",
            message="Meal plan entry not found.",
        ) from None
    return Response(status_code=204)
