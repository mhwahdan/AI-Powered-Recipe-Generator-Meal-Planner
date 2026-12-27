import pytest

from app.ai.dietary import ingredient_violates_diet, recipe_passes_dietary_check
from app.shared.schemas import Diet, Ingredient, RecipeContent


def _recipe(
    *,
    title: str = "Simple Dish",
    instructions: str = "Mix everything.",
    ingredient_names: list[str],
    dietary_tags: list[Diet] | None = None,
) -> RecipeContent:
    return RecipeContent(
        title=title,
        instructions=instructions,
        ingredients=[Ingredient(name=name, quantity="1") for name in ingredient_names],
        dietary_tags=dietary_tags or [],
        servings=2,
        total_minutes=15,
    )


@pytest.mark.parametrize(
    ("diet", "ingredient"),
    [
        # vegetarian
        (Diet.VEGETARIAN, "chicken breast"),
        (Diet.VEGETARIAN, "ground beef"),
        (Diet.VEGETARIAN, "pork chop"),
        (Diet.VEGETARIAN, "crispy bacon"),
        (Diet.VEGETARIAN, "sliced ham"),
        (Diet.VEGETARIAN, "white fish fillet"),
        (Diet.VEGETARIAN, "shrimp"),
        (Diet.VEGETARIAN, "gelatin"),
        # vegan
        (Diet.VEGAN, "chicken"),
        (Diet.VEGAN, "beef"),
        (Diet.VEGAN, "pork"),
        (Diet.VEGAN, "bacon"),
        (Diet.VEGAN, "ham"),
        (Diet.VEGAN, "fish"),
        (Diet.VEGAN, "shrimp"),
        (Diet.VEGAN, "gelatin"),
        (Diet.VEGAN, "honey"),
        (Diet.VEGAN, "whole milk"),
        (Diet.VEGAN, "unsalted butter"),
        (Diet.VEGAN, "cheddar cheese"),
        (Diet.VEGAN, "heavy cream"),
        (Diet.VEGAN, "Greek yogurt"),
        (Diet.VEGAN, "Eggs"),
        (Diet.VEGAN, "buttermilk"),
        (Diet.VEGAN, "crème fraîche"),
        # pescatarian
        (Diet.PESCATARIAN, "chicken"),
        (Diet.PESCATARIAN, "beef"),
        (Diet.PESCATARIAN, "pork"),
        (Diet.PESCATARIAN, "bacon"),
        (Diet.PESCATARIAN, "ham"),
        (Diet.PESCATARIAN, "gelatin"),
        # gluten_free
        (Diet.GLUTEN_FREE, "wheat"),
        (Diet.GLUTEN_FREE, "all-purpose flour"),
        (Diet.GLUTEN_FREE, "sourdough bread"),
        (Diet.GLUTEN_FREE, "pasta"),
        (Diet.GLUTEN_FREE, "soy sauce"),
        (Diet.GLUTEN_FREE, "pearl barley"),
        (Diet.GLUTEN_FREE, "beer"),
        # dairy_free
        (Diet.DAIRY_FREE, "milk"),
        (Diet.DAIRY_FREE, "butter"),
        (Diet.DAIRY_FREE, "parmesan cheese"),
        (Diet.DAIRY_FREE, "sour cream"),
        (Diet.DAIRY_FREE, "yogurt"),
        (Diet.DAIRY_FREE, "buttermilk"),
        (Diet.DAIRY_FREE, "crème fraîche"),
        # nut_free
        (Diet.NUT_FREE, "sliced almonds"),
        (Diet.NUT_FREE, "walnut halves"),
        (Diet.NUT_FREE, "roasted peanuts"),
        (Diet.NUT_FREE, "almond milk"),
        (Diet.NUT_FREE, "peanut butter"),
        (Diet.NUT_FREE, "almond flour"),
        # halal
        (Diet.HALAL, "pork"),
        (Diet.HALAL, "bacon"),
        (Diet.HALAL, "ham"),
        (Diet.HALAL, "gelatin"),
        (Diet.HALAL, "red wine"),
        (Diet.HALAL, "lager beer"),
        # kosher
        (Diet.KOSHER, "pork"),
        (Diet.KOSHER, "bacon"),
        (Diet.KOSHER, "ham"),
        (Diet.KOSHER, "shrimp"),
        (Diet.KOSHER, "gelatin"),
    ],
)
def test_dietary_check_rejects_forbidden_words(diet: Diet, ingredient: str) -> None:
    """AC-REC-03, AC-REC-04, REC-04: whole-word, case-, accent-, and plural-insensitive matches."""
    assert ingredient_violates_diet(ingredient, diet) is True


@pytest.mark.parametrize(
    ("diet", "ingredient"),
    [
        # Whole words: eggplant does not match egg
        (Diet.VEGAN, "eggplant"),
        (Diet.VEGAN, "roasted eggplants"),
        # Safe phrases from REC-04 and obvious equivalents
        (Diet.DAIRY_FREE, "coconut milk"),
        (Diet.DAIRY_FREE, "peanut butter"),
        (Diet.DAIRY_FREE, "almond milk"),
        (Diet.DAIRY_FREE, "oat milk"),
        (Diet.DAIRY_FREE, "soy milk"),
        (Diet.DAIRY_FREE, "vegan cheese"),
        (Diet.DAIRY_FREE, "butternut squash"),
        (Diet.DAIRY_FREE, "cream of tartar"),
        (Diet.VEGAN, "coconut milk"),
        (Diet.VEGAN, "peanut butter"),
        (Diet.VEGAN, "almond milk"),
        (Diet.VEGAN, "oat milk"),
        (Diet.VEGAN, "vegan cheese"),
        (Diet.VEGAN, "butternut squash"),
        (Diet.VEGAN, "cream of tartar"),
        (Diet.GLUTEN_FREE, "rice flour"),
        (Diet.GLUTEN_FREE, "corn tortilla"),
        (Diet.GLUTEN_FREE, "gluten-free pasta"),
        (Diet.GLUTEN_FREE, "almond flour"),
        (Diet.NUT_FREE, "nutmeg"),
        (Diet.NUT_FREE, "butternut squash"),
        (Diet.NUT_FREE, "ground nutmeg"),
        (Diet.HALAL, "red wine vinegar"),
        (Diet.HALAL, "apple cider vinegar"),
        # Pescatarian allows fish and shrimp
        (Diet.PESCATARIAN, "salmon fish fillet"),
        (Diet.PESCATARIAN, "shrimp"),
        # low_carb has no word list
        (Diet.LOW_CARB, "pasta"),
        (Diet.LOW_CARB, "bread"),
        (Diet.LOW_CARB, "honey"),
    ],
)
def test_dietary_check_allows_safe_phrases_and_non_matches(diet: Diet, ingredient: str) -> None:
    """AC-REC-04, REC-04: safe phrases are removed first and low_carb has no word list."""
    assert ingredient_violates_diet(ingredient, diet) is False


def test_safe_phrases_do_not_leak_across_diets() -> None:
    """AC-REC-04, REC-04: a safe phrase for one diet can still be forbidden for another."""
    assert ingredient_violates_diet("almond milk", Diet.VEGAN) is False
    assert ingredient_violates_diet("almond milk", Diet.DAIRY_FREE) is False
    assert ingredient_violates_diet("almond milk", Diet.NUT_FREE) is True

    assert ingredient_violates_diet("peanut butter", Diet.VEGAN) is False
    assert ingredient_violates_diet("peanut butter", Diet.DAIRY_FREE) is False
    assert ingredient_violates_diet("peanut butter", Diet.NUT_FREE) is True

    assert ingredient_violates_diet("almond flour", Diet.GLUTEN_FREE) is False
    assert ingredient_violates_diet("almond flour", Diet.NUT_FREE) is True


def test_dietary_check_only_inspects_ingredient_names() -> None:
    """REC-04: title and instructions are not checked, only ingredient names."""
    recipe = _recipe(
        title="Better Than Chicken Bacon Pasta",
        instructions="Skip the beef, milk, butter, and wine; cook the lentils.",
        ingredient_names=["green lentils", "olive oil", "garlic"],
    )
    assert recipe_passes_dietary_check(
        recipe,
        [Diet.VEGAN, Diet.GLUTEN_FREE, Diet.DAIRY_FREE, Diet.NUT_FREE, Diet.HALAL, Diet.KOSHER],
    )
