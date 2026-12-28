from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Protocol

from pydantic import BaseModel, BeforeValidator, Field

from app.shared.recipe_search import SourceRecipe
from app.shared.schemas import (
    Calories,
    Diet,
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    MealType,
    RecipeContent,
    _clean_text,
)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class AiError(Exception):
    """Base error raised when recipe or meal plan generation fails."""


class AiUnavailableError(AiError):
    """Raised when the AI service is unreachable, rate-limited, or misconfigured."""


class InvalidResponseReason(StrEnum):
    EMPTY = "empty"
    BAD_JSON = "bad_json"
    SCHEMA = "schema"
    WRONG_COUNT = "wrong_count"
    DUPLICATE_SLOT = "duplicate_slot"
    DIETARY = "dietary"
    CUT_OFF = "cut_off"
    NO_VALID_RECIPE = "no_valid_recipe"


class AiInvalidResponseError(AiError):
    """Raised when the AI service returns an unusable or incomplete answer."""

    def __init__(
        self,
        message: str,
        *,
        reason: InvalidResponseReason | None = None,
        diet: Diet | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.diet = diet


class AiTimeoutError(AiError):
    """Raised when generation exceeds the total time budget."""


class GeneratedMeal(BaseModel):
    day: Annotated[int, Field(strict=True, ge=1, le=7)]
    meal: MealType
    title: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=200)]
    description: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=500)]
    main_ingredients: Annotated[
        list[Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=100)]],
        Field(min_length=1, max_length=20),
    ]
    calories_per_serving: Calories = None


class GeneratedMealPlan(BaseModel):
    title: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=200)]
    meals: list[GeneratedMeal]


@dataclass(frozen=True)
class MealRecipeRequest:
    title: str
    description: str
    dietary_preferences: list[Diet]
    servings: int
    count: int = 1
    calories_per_serving: int | None = None


class RecipeGenerator(Protocol):
    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Sequence[SourceRecipe] = (),
    ) -> list[RecipeContent]: ...

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan: ...
