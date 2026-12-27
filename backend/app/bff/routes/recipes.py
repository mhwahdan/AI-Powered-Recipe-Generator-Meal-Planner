from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from app.bff.access import require_user_core_api
from app.bff.proxy import forward_to_core_api
from app.bff.renewal import UserCoreApi
from app.shared.errors import Error
from app.shared.schemas import (
    GeneratedRecipes,
    GenerateRecipesRequest,
    Rating,
    RatingInput,
    Recipe,
    RecipeContent,
    RecipePage,
)

router = APIRouter(tags=["recipes"])


@router.post(
    "/bff/recipes/generate",
    operation_id="bffGenerateRecipes",
    summary="Generate recipes without saving them",
    response_model=GeneratedRecipes,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
        429: {
            "model": Error,
            "description": "Daily generation limit reached (`daily_limit_reached`)",
        },
        502: {
            "model": Error,
            "description": "Gemini's answer was unusable (`ai_invalid_response`)",
        },
        503: {"model": Error, "description": "Gemini is down or over its quota (`ai_unavailable`)"},
        504: {"model": Error, "description": "Gemini took too long (`ai_timeout`)"},
    },
)
def bff_generate_recipes(
    payload: GenerateRecipesRequest,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "POST", "/api/recipes/generate", payload=payload)


@router.get(
    "/bff/recipes",
    operation_id="bffListRecipes",
    summary="List saved recipes, newest first",
    response_model=RecipePage,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_list_recipes(
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
    page: Annotated[int, Query(ge=1, le=10000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Response:
    return forward_to_core_api(
        user_api,
        "GET",
        "/api/recipes",
        params={"page": page, "page_size": page_size},
    )


@router.post(
    "/bff/recipes",
    operation_id="bffSaveRecipe",
    summary="Save a recipe",
    status_code=201,
    response_model=Recipe,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_save_recipe(
    payload: RecipeContent,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "POST", "/api/recipes", payload=payload)


@router.get(
    "/bff/recipes/{recipe_id}",
    operation_id="bffGetRecipe",
    summary="Get one saved recipe",
    response_model=Recipe,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_get_recipe(
    recipe_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "GET", f"/api/recipes/{recipe_id}")


@router.delete(
    "/bff/recipes/{recipe_id}",
    operation_id="bffDeleteRecipe",
    summary="Delete a saved recipe",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        409: {
            "model": Error,
            "description": "The recipe is used in a meal plan (`recipe_in_use`)",
        },
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_delete_recipe(
    recipe_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "DELETE", f"/api/recipes/{recipe_id}")


@router.put(
    "/bff/recipes/{recipe_id}/rating",
    operation_id="bffRateRecipe",
    summary="Add or replace the rating of a saved recipe",
    response_model=Rating,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_rate_recipe(
    recipe_id: UUID,
    payload: RatingInput,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(
        user_api,
        "PUT",
        f"/api/recipes/{recipe_id}/rating",
        payload=payload,
    )


@router.delete(
    "/bff/recipes/{recipe_id}/rating",
    operation_id="bffDeleteRating",
    summary="Remove a rating",
    status_code=204,
    response_class=Response,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_delete_rating(
    recipe_id: UUID,
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "DELETE", f"/api/recipes/{recipe_id}/rating")
