import unicodedata
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    ValidationError,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError

SERVICE_UNAVAILABLE_MESSAGE = "The service is temporarily unavailable. Please try again."
DEMO_EMAIL = "demo@example.com"
THEMEALDB_HOST = "www.themealdb.com"
MAX_INSPIRATION_ITEMS = 3
MAX_NOTES_LENGTH = 500
MAX_CALORIES_PER_SERVING = 5000


class FieldError(BaseModel):
    field: str
    message: str


class Error(BaseModel):
    code: str
    message: str
    fields: list[FieldError]


class Health(BaseModel):
    status: Literal["ok"]


class User(BaseModel):
    id: UUID
    email: str


class Diet(StrEnum):
    VEGETARIAN = "vegetarian"
    VEGAN = "vegan"
    PESCATARIAN = "pescatarian"
    GLUTEN_FREE = "gluten_free"
    DAIRY_FREE = "dairy_free"
    NUT_FREE = "nut_free"
    HALAL = "halal"
    KOSHER = "kosher"
    LOW_CARB = "low_carb"


def _clean_text(value: object) -> object:
    if not isinstance(value, str):
        return value
    if "\x00" in value:
        raise ValueError("Text must not contain null characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Text must be valid UTF-8.") from None
    return value.strip()


def _clean_optional_text(value: object) -> object:
    if value is None:
        return None
    cleaned = _clean_text(value)
    if isinstance(cleaned, str) and cleaned == "":
        return None
    return cleaned


OptionalNotes = Annotated[
    Annotated[str, Field(max_length=MAX_NOTES_LENGTH)] | None,
    BeforeValidator(_clean_optional_text),
]


# An estimate in kcal, or None when there is none (CAL-01).
Calories = Annotated[int, Field(strict=True, ge=1, le=MAX_CALORIES_PER_SERVING)] | None


def _dedupe_diets(value: list[Diet]) -> list[Diet]:
    return list(dict.fromkeys(value))


def validate_inspiration_url(value: object) -> object:
    """Validate that an inspiration link uses https://www.themealdb.com/ with no tricks."""
    if not isinstance(value, str):
        return value
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("URL must be valid UTF-8.") from None
    if (
        not value
        or "\\" in value
        or any(ch.isspace() or unicodedata.category(ch)[0] == "C" for ch in value)
    ):
        raise ValueError("URL must be on https://www.themealdb.com/.")
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("URL must be on https://www.themealdb.com/.") from None
    if (
        parts.scheme != "https"
        or parts.hostname != THEMEALDB_HOST
        or parts.username is not None
        or parts.password is not None
        or port is not None
        or parts.netloc.lower() != THEMEALDB_HOST
    ):
        raise ValueError("URL must be on https://www.themealdb.com/.")
    return value


class Inspiration(BaseModel):
    source_id: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=50)]
    title: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=200)]
    url: Annotated[
        str,
        BeforeValidator(validate_inspiration_url),
        Field(min_length=1, max_length=500),
    ]


def validate_photo_url(value: object) -> object:
    """Accept only pictures served from https://www.themealdb.com/images/."""
    checked = validate_inspiration_url(value)
    if isinstance(checked, str):
        path = urlsplit(checked).path
        if not path.startswith("/images/") or ".." in path or "%" in path:
            raise ValueError("URL must be on https://www.themealdb.com/images/.")
    return checked


class RecipePhoto(BaseModel):
    """A photo of a similar real dish, never of the generated recipe itself (IMG-01)."""

    title: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=200)]
    url: Annotated[
        str,
        BeforeValidator(validate_inspiration_url),
        Field(min_length=1, max_length=500),
    ]
    image_url: Annotated[
        str,
        BeforeValidator(validate_photo_url),
        Field(min_length=1, max_length=500),
    ]


class Ingredient(BaseModel):
    name: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=100)]
    quantity: Annotated[str, BeforeValidator(_clean_text), Field(max_length=60)] | None


class RecipeContent(BaseModel):
    title: Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=200)]
    instructions: Annotated[
        str,
        BeforeValidator(_clean_text),
        Field(min_length=1, max_length=10000),
    ]
    ingredients: Annotated[list[Ingredient], Field(min_length=1, max_length=50)]
    dietary_tags: Annotated[list[Diet], AfterValidator(_dedupe_diets)]
    servings: Annotated[int, Field(strict=True, ge=1, le=12)]
    total_minutes: Annotated[int, Field(strict=True, ge=1, le=10080)] | None
    calories_per_serving: Calories = None
    photo: RecipePhoto | None = None
    inspired_by: Annotated[list[Inspiration], Field(max_length=MAX_INSPIRATION_ITEMS)] = Field(
        default_factory=list
    )


class GenerateRecipesRequest(BaseModel):
    ingredients: list[
        Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=60)]
    ] = Field(default_factory=list, max_length=30)
    dietary_preferences: Annotated[list[Diet], AfterValidator(_dedupe_diets)] = Field(
        default_factory=list
    )
    notes: OptionalNotes = None
    servings: Annotated[int, Field(strict=True, ge=1, le=12)] = 2
    count: Annotated[int, Field(strict=True, ge=1, le=3)] = 3
    fresh: Annotated[bool, Field(strict=True)] = False

    @model_validator(mode="after")
    def _require_ingredients_or_preferences(self) -> "GenerateRecipesRequest":
        if not self.ingredients and not self.dietary_preferences and not self.notes:
            raise ValidationError.from_exception_data(
                title=type(self).__name__,
                line_errors=[
                    InitErrorDetails(
                        type=PydanticCustomError(
                            "value_error",
                            "Add an ingredient, a dietary preference or a note.",
                        ),
                        loc=("ingredients",),
                        input=self.ingredients,
                    )
                ],
            )
        return self


class GeneratedRecipes(BaseModel):
    recipes: list[RecipeContent]
    inspired_by: Annotated[list[Inspiration], Field(max_length=MAX_INSPIRATION_ITEMS)]


class RatingInput(BaseModel):
    stars: Annotated[int, Field(strict=True, ge=1, le=5)]
    comment: Annotated[
        Annotated[str, Field(max_length=1000)] | None,
        BeforeValidator(_clean_optional_text),
    ] = None


class Rating(BaseModel):
    stars: Annotated[int, Field(strict=True, ge=1, le=5)]
    comment: str | None
    updated_at: datetime


class Recipe(RecipeContent):
    id: UUID
    calories_per_serving: Calories
    photo: RecipePhoto | None
    inspired_by: Annotated[list[Inspiration], Field(max_length=MAX_INSPIRATION_ITEMS)]
    rating: Rating | None
    created_at: datetime


class Page[T](BaseModel):
    items: list[T]
    page: int
    page_size: int
    total: int


class RecipePage(Page[Recipe]):
    pass


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class MealType(StrEnum):
    BREAKFAST = "breakfast"
    LUNCH = "lunch"
    DINNER = "dinner"


class GenerateMealPlanRequest(BaseModel):
    ingredients: list[
        Annotated[str, BeforeValidator(_clean_text), Field(min_length=1, max_length=60)]
    ] = Field(default_factory=list, max_length=30)
    dietary_preferences: Annotated[list[Diet], AfterValidator(_dedupe_diets)] = Field(
        default_factory=list
    )
    notes: OptionalNotes = None
    servings: Annotated[int, Field(strict=True, ge=1, le=12)] = 2

    @model_validator(mode="after")
    def _require_ingredients_or_preferences(self) -> "GenerateMealPlanRequest":
        if not self.ingredients and not self.dietary_preferences and not self.notes:
            raise ValidationError.from_exception_data(
                title=type(self).__name__,
                line_errors=[
                    InitErrorDetails(
                        type=PydanticCustomError(
                            "value_error",
                            "Add an ingredient, a dietary preference or a note.",
                        ),
                        loc=("ingredients",),
                        input=self.ingredients,
                    )
                ],
            )
        return self


class Job(BaseModel):
    id: UUID
    status: JobStatus
    meal_plan_id: UUID | None
    error: Error | None
    created_at: datetime


class ActiveJob(BaseModel):
    job: Job | None


class MealPlanEntry(BaseModel):
    id: UUID
    day: Annotated[int, Field(strict=True, ge=1, le=7)]
    meal: MealType
    title: str
    description: str
    calories_per_serving: Calories
    recipe_id: UUID | None


class MealPlanSummary(BaseModel):
    id: UUID
    title: str
    dietary_preferences: list[Diet]
    servings: int
    created_at: datetime


class MealPlan(MealPlanSummary):
    entries: Annotated[list[MealPlanEntry], Field(min_length=21, max_length=21)]


class MealPlanPage(Page[MealPlanSummary]):
    pass


class NameCount(BaseModel):
    name: str
    count: int


class RatedRecipe(BaseModel):
    id: UUID
    title: str
    stars: int


class Stats(BaseModel):
    total_recipes: int
    total_meal_plans: int
    recipes_last_7_days: int
    top_ingredients: Annotated[list[NameCount], Field(max_length=5)]
    by_diet: list[NameCount]
    average_rating: float | None
    highest_rated: Annotated[list[RatedRecipe], Field(max_length=5)]
