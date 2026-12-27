import asyncio
import itertools

import pytest

from app.ai.dietary import ingredients_pass_dietary_check, recipe_passes_dietary_check
from app.ai.interface import MealRecipeRequest
from app.ai.sample import DEFAULT_SAMPLE_PLAN_DELAY_SECONDS, SampleRecipeGenerator
from app.ai.sample_data import SAMPLE_PLAN_MEALS, SAMPLE_RECIPES
from app.shared.schemas import (
    Diet,
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    MealType,
    RecipeContent,
)


def test_sample_data_has_at_least_eight_valid_recipes_for_two_servings() -> None:
    """AC-REC-01, AC-REC-03, REC-10: at least 8 valid sample recipes, all for 2 servings."""
    assert len(SAMPLE_RECIPES) >= 8
    for sample in SAMPLE_RECIPES:
        recipe = RecipeContent(
            title=sample.title,
            instructions=sample.instructions,
            ingredients=[Ingredient(name=n, quantity=q) for n, q in sample.ingredients],
            dietary_tags=sorted(sample.dietary_tags),
            servings=2,
            total_minutes=sample.total_minutes,
        )
        assert recipe.servings == 2
        assert recipe_passes_dietary_check(recipe, list(sample.dietary_tags)), sample.title


@pytest.mark.parametrize("diet", list(Diet))
def test_sample_mode_returns_at_least_one_passing_recipe_for_each_diet(diet: Diet) -> None:
    """AC-REC-03, REC-10: each preference alone returns at least 1 valid recipe."""
    generator = SampleRecipeGenerator()
    request = GenerateRecipesRequest(dietary_preferences=[diet], count=3)

    recipes = asyncio.run(generator.generate_recipes(request))

    assert 1 <= len(recipes) <= 3
    for recipe in recipes:
        assert recipe.servings == 2
        assert recipe.dietary_tags == [diet]
        assert recipe_passes_dietary_check(recipe, [diet])


def test_sample_mode_returns_at_least_one_recipe_for_all_diets_together() -> None:
    """AC-REC-03, REC-10: all preferences together return at least 1 valid recipe."""
    all_diets = list(Diet)
    generator = SampleRecipeGenerator()
    request = GenerateRecipesRequest(dietary_preferences=all_diets, count=3)

    recipes = asyncio.run(generator.generate_recipes(request))

    assert 1 <= len(recipes) <= 3
    for recipe in recipes:
        assert recipe.servings == 2
        assert recipe.dietary_tags == all_diets
        assert recipe_passes_dietary_check(recipe, all_diets)


def test_sample_mode_ranks_by_matching_ingredients_ignoring_case_and_plurals() -> None:
    """AC-REC-01, REC-10: most matching ingredients first, case/plural-insensitive, stable order."""
    generator = SampleRecipeGenerator()
    request = GenerateRecipesRequest(
        ingredients=["TOMATOES", "cheese", "bread"],
        servings=6,
        count=3,
    )

    first_run = asyncio.run(generator.generate_recipes(request))
    second_run = asyncio.run(generator.generate_recipes(request))

    assert len(first_run) == 3
    assert first_run == second_run
    # Sample recipes always keep servings=2 even when the request asks for 6.
    assert all(recipe.servings == 2 for recipe in first_run)
    assert all(recipe.dietary_tags == [] for recipe in first_run)

    def _match_score(recipe: RecipeContent) -> int:
        names = " ".join(ing.name.lower() for ing in recipe.ingredients)
        hits = 0
        for term in ("tomato", "cheese", "bread"):
            if term in names:
                hits += 1
        return hits

    scores = [_match_score(recipe) for recipe in first_run]
    assert scores[0] == 3
    assert scores == sorted(scores, reverse=True)


def test_sample_mode_respects_count_and_deduplicates_tags() -> None:
    """REC-10, REC-14: count limits results and dietary_tags match deduplicated preferences."""
    generator = SampleRecipeGenerator()
    request = GenerateRecipesRequest(
        ingredients=["tomato"],
        dietary_preferences=[Diet.VEGAN, Diet.GLUTEN_FREE, Diet.VEGAN],
        count=1,
    )

    recipes = asyncio.run(generator.generate_recipes(request))

    assert len(recipes) == 1
    assert recipes[0].dietary_tags == [Diet.VEGAN, Diet.GLUTEN_FREE]
    assert recipe_passes_dietary_check(recipes[0], [Diet.VEGAN, Diet.GLUTEN_FREE])


def test_sample_plan_meals_pass_their_own_dietary_tags() -> None:
    """PLAN-10, PLAN-12: every sample meal passes dietary checks for its declared tags."""
    by_meal: dict[MealType, int] = {meal: 0 for meal in MealType}
    for meal in SAMPLE_PLAN_MEALS:
        by_meal[meal.meal] += 1
        assert meal.title.strip()
        assert meal.description.strip()
        assert meal.main_ingredients
        assert ingredients_pass_dietary_check(meal.main_ingredients, list(meal.dietary_tags)), (
            meal.title
        )
    assert all(count >= 2 for count in by_meal.values())


def test_sample_meal_plan_all_512_diet_combinations() -> None:
    """AC-PLAN-01, PLAN-10, PLAN-12: every one of 512 diet combinations yields a valid week."""
    all_diets = list(Diet)
    assert len(all_diets) == 9
    expected_slots = {(day, meal) for day in range(1, 8) for meal in MealType}
    generator = SampleRecipeGenerator(plan_delay_seconds=0.0)

    count = 0
    for bits in itertools.product((False, True), repeat=len(all_diets)):
        count += 1
        diets = [diet for diet, enabled in zip(all_diets, bits, strict=True) if enabled]
        request = GenerateMealPlanRequest(
            ingredients=["tomato"] if not diets else [],
            dietary_preferences=diets,
            servings=2,
        )
        plan = asyncio.run(generator.generate_meal_plan(request))
        assert plan.title.strip()
        assert len(plan.meals) == 21
        assert {(meal.day, meal.meal) for meal in plan.meals} == expected_slots
        for meal in plan.meals:
            assert meal.title.strip()
            assert meal.description.strip()
            assert ingredients_pass_dietary_check(meal.main_ingredients, diets), (
                f"diets={diets} meal={meal.title}"
            )
    assert count == 512


def test_sample_meal_plan_delay_setting() -> None:
    """PLAN-12: sample plan waits ~3s by default and skips sleeping when delay is 0."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    request = GenerateMealPlanRequest(ingredients=["tomato"])
    default_gen = SampleRecipeGenerator(sleep=fake_sleep)
    assert pytest.approx(3.0) == DEFAULT_SAMPLE_PLAN_DELAY_SECONDS
    asyncio.run(default_gen.generate_meal_plan(request))
    assert slept == [DEFAULT_SAMPLE_PLAN_DELAY_SECONDS]

    slept.clear()
    fast_gen = SampleRecipeGenerator(plan_delay_seconds=0.0, sleep=fake_sleep)
    asyncio.run(fast_gen.generate_meal_plan(request))
    assert slept == []


def test_sample_meal_recipe_all_512_diet_combinations() -> None:
    """AC-PLAN-08, PLAN-15: sample meal recipe returns 1 valid recipe for all 512 diet combos."""
    all_diets = list(Diet)
    assert len(all_diets) == 9
    generator = SampleRecipeGenerator(plan_delay_seconds=0.0)

    count = 0
    for bits in itertools.product((False, True), repeat=len(all_diets)):
        count += 1
        diets = [diet for diet, enabled in zip(all_diets, bits, strict=True) if enabled]
        request = MealRecipeRequest(
            title="Herb Tomato & Zucchini Skillet",
            description="Quick pan-cooked vegetables with herbs.",
            dietary_preferences=diets,
            servings=4,
            count=1,
        )
        recipes = asyncio.run(generator.generate_recipes(request))
        assert len(recipes) == 1
        recipe = recipes[0]
        assert recipe.servings == 2
        assert recipe.dietary_tags == diets
        assert recipe_passes_dietary_check(recipe, diets), f"diets={diets} recipe={recipe.title}"
    assert count == 512
