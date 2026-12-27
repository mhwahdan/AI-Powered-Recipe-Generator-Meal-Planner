import asyncio

import pytest

from app.ai.dietary import recipe_passes_dietary_check
from app.ai.sample import SampleRecipeGenerator
from app.ai.sample_data import SAMPLE_RECIPES
from app.shared.schemas import Diet, GenerateRecipesRequest, Ingredient, RecipeContent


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
