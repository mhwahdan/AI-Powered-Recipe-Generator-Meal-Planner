from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.ai import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    RecipeGenerator,
    create_recipe_generator,
)
from app.api.settings import ApiSettings
from app.shared.errors import AppError, Error
from app.shared.schemas import GeneratedRecipes, GenerateRecipesRequest

router = APIRouter(tags=["recipes"])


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
