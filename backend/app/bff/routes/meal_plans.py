from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.bff.access import require_user_core_api
from app.bff.meal_plans import (
    MealPlansView,
    MealPlanWeek,
    build_meal_plan_week,
    build_meal_plans_view,
)
from app.bff.proxy import forward_to_core_api, request_core_api
from app.bff.renewal import UserCoreApi
from app.shared.errors import Error
from app.shared.schemas import GenerateMealPlanRequest, Job, Recipe

router = APIRouter(tags=["meal-plans"])


@router.post(
    "/bff/meal-plans/generate",
    operation_id="bffGenerateMealPlan",
    summary="Start generating a weekly plan",
    status_code=202,
    response_model=Job,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        409: {
            "model": Error,
            "description": "The user already has a plan being generated (`job_in_progress`)",
        },
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
        429: {
            "model": Error,
            "description": "Daily generation limit reached (`daily_limit_reached`)",
        },
        503: {
            "model": Error,
            "description": "A service we depend on can't be reached (`service_unavailable`)",
        },
    },
)
def bff_generate_meal_plan(
    payload: GenerateMealPlanRequest,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "POST", "/api/meal-plans/generate", payload=payload)


@router.get(
    "/bff/jobs/{job_id}",
    operation_id="bffGetJob",
    summary="Check a generation job",
    response_model=Job,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_get_job(
    job_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "GET", f"/api/jobs/{job_id}")


@router.get(
    "/bff/meal-plans",
    operation_id="bffGetMealPlansPage",
    summary="One page of saved plans, with the job in progress if any",
    response_model=MealPlansView,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_get_meal_plans_page(
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> MealPlansView:
    # Read the active job before the plans list: if a job finishes between the two
    # reads, the page still gets the job and the new plan instead of neither.
    active_job_res = request_core_api(user_api, "GET", "/api/jobs/active")
    plans_res = request_core_api(
        user_api,
        "GET",
        "/api/meal-plans",
        params={"page": page, "page_size": page_size},
    )
    return build_meal_plans_view(plans_res.data, active_job_res.data)


@router.get(
    "/bff/meal-plans/{plan_id}",
    operation_id="bffGetMealPlanWeek",
    summary="Get one meal plan arranged by day",
    response_model=MealPlanWeek,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_get_meal_plan_week(
    plan_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(
        user_api,
        "GET",
        f"/api/meal-plans/{plan_id}",
        transform=build_meal_plan_week,
    )


@router.delete(
    "/bff/meal-plans/{plan_id}",
    operation_id="bffDeleteMealPlan",
    summary="Delete a meal plan",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_delete_meal_plan(
    plan_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "DELETE", f"/api/meal-plans/{plan_id}")


@router.post(
    "/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    operation_id="bffCreateEntryRecipe",
    summary="Generate and save the full recipe for a planned meal",
    response_model=Recipe,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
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
def bff_create_entry_recipe(
    plan_id: UUID,
    entry_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(
        user_api,
        "POST",
        f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    )


@router.delete(
    "/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    operation_id="bffUnlinkEntryRecipe",
    summary="Remove a recipe from a planned meal",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_unlink_entry_recipe(
    plan_id: UUID,
    entry_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(
        user_api,
        "DELETE",
        f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
    )
