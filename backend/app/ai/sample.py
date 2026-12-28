import asyncio
from collections.abc import Awaitable, Callable, Sequence

from app.ai.dietary import (
    ingredients_pass_dietary_check,
    normalize_tokens,
    recipe_passes_dietary_check,
    tokens_contain_phrase,
)
from app.ai.interface import (
    AiInvalidResponseError,
    GeneratedMeal,
    GeneratedMealPlan,
    MealRecipeRequest,
)
from app.ai.sample_data import SAMPLE_PLAN_MEALS, SAMPLE_RECIPES, SamplePlanMeal, SampleRecipe
from app.shared.recipe_search import SourceRecipe
from app.shared.schemas import (
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    MealType,
    RecipeContent,
    RecipePhoto,
)

DEFAULT_SAMPLE_PLAN_DELAY_SECONDS = 3.0


def _collect_requested_phrases(ingredients: list[str]) -> list[list[str]]:
    requested_phrases: list[list[str]] = []
    seen_phrases: set[tuple[str, ...]] = set()
    for raw in ingredients:
        tokens = normalize_tokens(raw)
        key = tuple(tokens)
        if tokens and key not in seen_phrases:
            seen_phrases.add(key)
            requested_phrases.append(tokens)
    return requested_phrases


def _count_matching_ingredients(
    requested_phrases: list[list[str]],
    ingredient_names: tuple[str, ...],
) -> int:
    ingredient_tokens = [normalize_tokens(name) for name in ingredient_names]
    matches = 0
    for phrase in requested_phrases:
        if any(tokens_contain_phrase(tokens, phrase) for tokens in ingredient_tokens):
            matches += 1
    return matches


def _sample_photo(sample: SampleRecipe) -> RecipePhoto | None:
    if sample.similar_dish is None:
        return None
    meal_id, title, file_name = sample.similar_dish
    return RecipePhoto(
        title=title,
        url=f"https://www.themealdb.com/meal/{meal_id}",
        image_url=f"https://www.themealdb.com/images/media/meals/{file_name}",
    )


class SampleRecipeGenerator:
    """Returns deterministic fixed recipes and weekly plans when no Gemini key is configured."""

    def __init__(
        self,
        *,
        plan_delay_seconds: float = DEFAULT_SAMPLE_PLAN_DELAY_SECONDS,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._plan_delay_seconds = max(0.0, plan_delay_seconds)
        self._sleep = asyncio.sleep if sleep is None else sleep

    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Sequence[SourceRecipe] = (),
    ) -> list[RecipeContent]:
        _ = inspiration
        required_diets = set(request.dietary_preferences)
        if isinstance(request, MealRecipeRequest):
            meal_title_tokens = tuple(normalize_tokens(request.title))
            meal_word_set = set(meal_title_tokens) | set(normalize_tokens(request.description))
            scored: list[tuple[int, int, SampleRecipe]] = []
            for index, sample in enumerate(SAMPLE_RECIPES):
                if not required_diets.issubset(sample.dietary_tags):
                    continue
                sample_title_tokens = tuple(normalize_tokens(sample.title))
                exact_title = 1 if sample_title_tokens == meal_title_tokens else 0
                sample_words = set(sample_title_tokens)
                for name, _quantity in sample.ingredients:
                    sample_words.update(normalize_tokens(name))
                overlap = len(meal_word_set & sample_words)
                score = exact_title * 1000 + overlap
                scored.append((-score, index, sample))
        else:
            requested_phrases = _collect_requested_phrases(request.ingredients)
            scored = []
            for index, sample in enumerate(SAMPLE_RECIPES):
                if not required_diets.issubset(sample.dietary_tags):
                    continue
                names = tuple(name for name, _quantity in sample.ingredients)
                score = _count_matching_ingredients(requested_phrases, names)
                scored.append((-score, index, sample))

        scored.sort(key=lambda entry: (entry[0], entry[1]))

        results: list[RecipeContent] = []
        for _neg_score, _index, sample in scored:
            recipe = RecipeContent.model_validate(
                {
                    "title": sample.title,
                    "instructions": sample.instructions,
                    "ingredients": [
                        Ingredient(name=name, quantity=quantity)
                        for name, quantity in sample.ingredients
                    ],
                    "dietary_tags": list(request.dietary_preferences),
                    "servings": 2,
                    "total_minutes": sample.total_minutes,
                    "calories_per_serving": sample.calories_per_serving,
                    "photo": _sample_photo(sample),
                }
            )
            if not recipe_passes_dietary_check(recipe, request.dietary_preferences):
                continue
            results.append(recipe)
            if len(results) >= request.count:
                break

        if not results:
            raise AiInvalidResponseError("No sample recipes matched the requested preferences.")
        return results

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        if self._plan_delay_seconds > 0:
            await self._sleep(self._plan_delay_seconds)

        required_diets = set(request.dietary_preferences)
        requested_phrases = _collect_requested_phrases(request.ingredients)
        by_meal: dict[MealType, list[SamplePlanMeal]] = {}

        for meal_type in MealType:
            scored: list[tuple[int, int, SamplePlanMeal]] = []
            for index, sample in enumerate(SAMPLE_PLAN_MEALS):
                if sample.meal != meal_type:
                    continue
                if not required_diets.issubset(sample.dietary_tags):
                    continue
                if not ingredients_pass_dietary_check(
                    sample.main_ingredients, request.dietary_preferences
                ):
                    continue
                score = _count_matching_ingredients(requested_phrases, sample.main_ingredients)
                scored.append((-score, index, sample))
            scored.sort(key=lambda entry: (entry[0], entry[1]))
            if not scored:
                raise AiInvalidResponseError("No sample meals matched the requested preferences.")
            by_meal[meal_type] = [entry[2] for entry in scored]

        meals: list[GeneratedMeal] = []
        for day in range(1, 8):
            for meal_type in MealType:
                options = by_meal[meal_type]
                chosen = options[(day - 1) % len(options)]
                meals.append(
                    GeneratedMeal(
                        day=day,
                        meal=meal_type,
                        title=chosen.title,
                        description=chosen.description,
                        main_ingredients=list(chosen.main_ingredients),
                        calories_per_serving=chosen.calories_per_serving,
                    )
                )

        if request.dietary_preferences:
            labels = ", ".join(
                diet.value.replace("_", " ").title() for diet in request.dietary_preferences[:2]
            )
            title = f"Sample {labels} Weekly Plan"
        else:
            title = "Sample Weekly Meal Plan"

        return GeneratedMealPlan(title=title, meals=meals)
