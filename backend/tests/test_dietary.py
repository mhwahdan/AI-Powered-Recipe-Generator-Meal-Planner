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
        # Newly added missed ingredients (review point 6)
        (Diet.NUT_FREE, "mixed nuts"),
        (Diet.NUT_FREE, "chopped nuts"),
        (Diet.NUT_FREE, "nutella"),
        (Diet.GLUTEN_FREE, "burger buns"),
        (Diet.GLUTEN_FREE, "baguette"),
        (Diet.GLUTEN_FREE, "sourdough"),
        (Diet.GLUTEN_FREE, "pita"),
        (Diet.GLUTEN_FREE, "naan"),
        (Diet.GLUTEN_FREE, "crackers"),
        (Diet.GLUTEN_FREE, "ramen"),
        (Diet.GLUTEN_FREE, "udon"),
        (Diet.GLUTEN_FREE, "orzo"),
        (Diet.GLUTEN_FREE, "lasagne"),
        (Diet.GLUTEN_FREE, "lasagna"),
        (Diet.GLUTEN_FREE, "fettuccine"),
        (Diet.GLUTEN_FREE, "linguine"),
        (Diet.GLUTEN_FREE, "ciabatta"),
        (Diet.GLUTEN_FREE, "focaccia"),
        (Diet.GLUTEN_FREE, "non-alcoholic beer"),
        (Diet.VEGAN, "half and half"),
        (Diet.VEGAN, "halloumi"),
        (Diet.VEGAN, "gruyere"),
        (Diet.VEGAN, "parmigiano"),
        (Diet.VEGAN, "pecorino"),
        (Diet.VEGAN, "burrata"),
        (Diet.DAIRY_FREE, "half and half"),
        (Diet.DAIRY_FREE, "halloumi"),
        (Diet.DAIRY_FREE, "gruyere"),
        (Diet.DAIRY_FREE, "parmigiano"),
        (Diet.DAIRY_FREE, "pecorino"),
        (Diet.DAIRY_FREE, "burrata"),
        (Diet.VEGAN, "worcestershire sauce"),
        (Diet.VEGETARIAN, "worcestershire sauce"),
        (Diet.VEGETARIAN, "meatballs"),
        (Diet.VEGETARIAN, "mince"),
        (Diet.VEGETARIAN, "minced meat"),
        (Diet.VEGAN, "meatballs"),
        (Diet.VEGAN, "mince"),
        (Diet.VEGAN, "minced meat"),
        (Diet.PESCATARIAN, "meatballs"),
        (Diet.PESCATARIAN, "mince"),
        (Diet.PESCATARIAN, "minced meat"),
        (Diet.HALAL, "marsala"),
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
        # Newly added safe phrases and prefix rules (review point 6)
        (Diet.VEGETARIAN, "oyster mushrooms"),
        (Diet.VEGAN, "oyster mushrooms"),
        (Diet.KOSHER, "oyster mushrooms"),
        (Diet.VEGETARIAN, "cauliflower steak"),
        (Diet.VEGAN, "cauliflower steak"),
        (Diet.PESCATARIAN, "cauliflower steak"),
        (Diet.VEGETARIAN, "minced garlic"),
        (Diet.VEGAN, "butter beans"),
        (Diet.DAIRY_FREE, "butter beans"),
        (Diet.VEGAN, "butter lettuce"),
        (Diet.DAIRY_FREE, "butter lettuce"),
        (Diet.VEGAN, "nut butter"),
        (Diet.DAIRY_FREE, "nut butter"),
        (Diet.VEGAN, "cream of coconut"),
        (Diet.DAIRY_FREE, "cream of coconut"),
        (Diet.VEGAN, "oat cream"),
        (Diet.DAIRY_FREE, "oat cream"),
        (Diet.VEGAN, "soy yogurt"),
        (Diet.DAIRY_FREE, "soy yogurt"),
        (Diet.VEGAN, "almond yogurt"),
        (Diet.DAIRY_FREE, "almond yogurt"),
        (Diet.VEGAN, "cashew cream"),
        (Diet.DAIRY_FREE, "cashew cream"),
        (Diet.VEGAN, "coconut yogurt"),
        (Diet.DAIRY_FREE, "coconut yogurt"),
        (Diet.VEGAN, "plant-based milk"),
        (Diet.DAIRY_FREE, "plant-based milk"),
        (Diet.VEGAN, "non-dairy milk"),
        (Diet.DAIRY_FREE, "non-dairy milk"),
        (Diet.VEGAN, "dairy-free cream cheese"),
        (Diet.DAIRY_FREE, "dairy-free cream cheese"),
        (Diet.VEGAN, "flax egg"),
        (Diet.VEGAN, "vegan parmesan"),
        (Diet.GLUTEN_FREE, "gluten-free breadcrumbs"),
        (Diet.GLUTEN_FREE, "gluten-free spaghetti"),
        (Diet.GLUTEN_FREE, "zucchini noodles"),
        (Diet.GLUTEN_FREE, "shirataki noodles"),
        (Diet.GLUTEN_FREE, "ginger beer"),
        (Diet.GLUTEN_FREE, "root beer"),
        (Diet.GLUTEN_FREE, "ginger ale"),
        (Diet.HALAL, "ginger ale"),
        (Diet.NUT_FREE, "nut-free chocolate"),
        (Diet.NUT_FREE, "coconut"),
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

    assert ingredient_violates_diet("vegan cheese", Diet.DAIRY_FREE) is False
    assert ingredient_violates_diet("vegan cheese", Diet.VEGAN) is False

    assert ingredient_violates_diet("gluten-free bread", Diet.GLUTEN_FREE) is False
    assert ingredient_violates_diet("gluten-free egg bread", Diet.VEGAN) is True

    assert ingredient_violates_diet("dairy-free chocolate with nuts", Diet.NUT_FREE) is True
    assert ingredient_violates_diet("dairy-free chicken", Diet.VEGAN) is True

    assert ingredient_violates_diet("nut butter", Diet.VEGAN) is False
    assert ingredient_violates_diet("nut butter", Diet.DAIRY_FREE) is False
    assert ingredient_violates_diet("nut butter", Diet.NUT_FREE) is True

    assert ingredient_violates_diet("egg-free mayonnaise", Diet.VEGAN) is False
    assert ingredient_violates_diet("egg-free cheddar", Diet.VEGAN) is True

    assert ingredient_violates_diet("meat-free meatballs", Diet.VEGETARIAN) is False
    assert ingredient_violates_diet("meat-free meatballs", Diet.VEGAN) is False
    assert ingredient_violates_diet("meat-free meatballs", Diet.PESCATARIAN) is False
    assert ingredient_violates_diet("meat-free cheddar", Diet.VEGAN) is True

    assert ingredient_violates_diet("alcohol-free marsala", Diet.HALAL) is False
    assert ingredient_violates_diet("non-alcoholic beer", Diet.GLUTEN_FREE) is True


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


@pytest.mark.parametrize(
    ("diet", "ingredient"),
    [
        # Trailing bracket notes reusing SAFE_PREFIXES
        (Diet.VEGAN, "butter (vegan)"),
        (Diet.DAIRY_FREE, "butter (vegan)"),
        (Diet.GLUTEN_FREE, "butter (vegan)"),
        (Diet.VEGAN, "cheese (vegan)"),
        (Diet.DAIRY_FREE, "cheese (vegan)"),
        (Diet.GLUTEN_FREE, "cheese (vegan)"),
        (Diet.VEGAN, "milk (plant-based)"),
        (Diet.DAIRY_FREE, "milk (plant-based)"),
        (Diet.VEGAN, "yogurt (dairy-free)"),
        (Diet.DAIRY_FREE, "yogurt (dairy-free)"),
        # Plant bacon across relevant diets
        (Diet.VEGAN, "coconut bacon"),
        (Diet.VEGETARIAN, "coconut bacon"),
        (Diet.PESCATARIAN, "coconut bacon"),
        (Diet.HALAL, "coconut bacon"),
        (Diet.KOSHER, "coconut bacon"),
        (Diet.VEGAN, "tempeh bacon"),
        (Diet.VEGETARIAN, "tempeh bacon"),
        (Diet.PESCATARIAN, "tempeh bacon"),
        (Diet.HALAL, "tempeh bacon"),
        (Diet.KOSHER, "tempeh bacon"),
        # Mock duck (allowed for meat-free diets; refused for gluten_free below)
        (Diet.VEGAN, "mock duck"),
        (Diet.VEGETARIAN, "mock duck"),
        (Diet.PESCATARIAN, "mock duck"),
        # Ham-free and fish-free phrases
        (Diet.VEGAN, "ham-free"),
        (Diet.VEGETARIAN, "ham-free"),
        (Diet.PESCATARIAN, "ham-free"),
        (Diet.HALAL, "ham-free"),
        (Diet.KOSHER, "ham-free"),
        (Diet.VEGAN, "fish-free"),
        (Diet.VEGETARIAN, "fish-free"),
        (Diet.VEGAN, "fish-free sauce"),
        (Diet.VEGETARIAN, "fish-free sauce"),
    ],
)
def test_dietary_check_accepts_new_safe_names_and_bracket_notes(
    diet: Diet,
    ingredient: str,
) -> None:
    """REC-04: safe plant substitutes, -free phrases, and scoped bracket notes pass."""
    assert ingredient_violates_diet(ingredient, diet) is False


@pytest.mark.parametrize(
    ("diet", "ingredient"),
    [
        (Diet.VEGAN, "chicken (dairy-free)"),
        (Diet.VEGAN, "chicken with vegan mayo"),
        (Diet.VEGAN, "milk"),
        (Diet.VEGAN, "butter (vegan) and cheddar cheese"),
        (Diet.VEGAN, "cheddar cheese, butter (vegan)"),
        (Diet.VEGAN, "butter (vegan), cheese"),
        (Diet.VEGAN, "chicken, rice (vegan)"),
        (Diet.GLUTEN_FREE, "bread (vegan)"),
        (Diet.HALAL, "ham"),
        (Diet.HALAL, "ham-free bacon"),
        (Diet.VEGAN, "ham-free bacon"),
        (Diet.VEGETARIAN, "ham-free bacon"),
        (Diet.PESCATARIAN, "ham-free bacon"),
        (Diet.KOSHER, "ham-free bacon"),
        (Diet.VEGAN, "bacon"),
        (Diet.VEGAN, "coconut, bacon"),
        (Diet.VEGAN, "duck"),
        (Diet.VEGAN, "fish sauce"),
        (Diet.GLUTEN_FREE, "mock duck"),
        # Additional food separators keep bracket notes scoped to one food
        (Diet.VEGAN, "butter (vegan) / cheese"),
        (Diet.VEGAN, "butter (vegan) & cheese"),
        (Diet.VEGAN, "butter (vegan) plus cheese"),
        (Diet.VEGAN, "butter (vegan) or cheese"),
        (Diet.VEGAN, "butter (vegan) with cheese"),
        (Diet.VEGAN, "cheese / butter (vegan)"),
    ],
)
def test_dietary_check_still_refuses_unprotected_foods_and_neighbors(
    diet: Diet,
    ingredient: str,
) -> None:
    """REC-04: bracket notes and safe phrases do not protect neighboring or unrelated foods."""
    assert ingredient_violates_diet(ingredient, diet) is True


@pytest.mark.parametrize(
    ("diet", "ingredient"),
    [
        (Diet.VEGAN, "chicken; cheese (vegan)"),
        (Diet.VEGAN, "chicken + mutton (vegan)"),
        (Diet.VEGAN, "chicken \u2013 cod (vegan)"),
        (Diet.VEGAN, "chicken \u2014 cod (vegan)"),
        (Diet.VEGAN, "chicken | cheese (vegan)"),
        (Diet.VEGAN, "chicken: cheese (vegan)"),
        (Diet.VEGAN, "chicken. cheese (vegan)"),
        (Diet.VEGAN, "chicken\ncheese (vegan)"),
        (Diet.VEGAN, "chicken - cheese (vegan)"),
        (Diet.VEGAN, "chicken- cheese (vegan)"),
        (Diet.VEGAN, "chicken -cheese (vegan)"),
        (Diet.VEGAN, "beef (chicken) (vegan)"),
        (Diet.VEGAN, "cheese (with chicken) (vegan)"),
        (Diet.VEGAN, "chicken and cheese (vegan)"),
        (Diet.VEGAN, "chicken with cheese (vegan)"),
        (Diet.GLUTEN_FREE, "soy, sauce"),
        (Diet.VEGAN, "bone; broth"),
    ],
)
def test_dietary_check_refuses_non_plain_word_food_before_bracket_note(
    diet: Diet,
    ingredient: str,
) -> None:
    """REC-04: bracket notes protect only a single plain-word food; whole name stays checked."""
    assert ingredient_violates_diet(ingredient, diet) is True


@pytest.mark.parametrize(
    "ingredient",
    [
        "butter (vegan)",
        "cream cheese (vegan)",
        "Butter (Vegan)",
        "crème fraîche (vegan)",
        "milk (plant-based)",
        "plant-based milk",
        "non-dairy yogurt",
        "yogurt (dairy-free)",
    ],
)
def test_dietary_check_keeps_plain_word_vegan_names_accepted(ingredient: str) -> None:
    """REC-04: plain-word foods with safe bracket notes or prefixes stay accepted for vegan."""
    assert ingredient_violates_diet(ingredient, Diet.VEGAN) is False


@pytest.mark.parametrize(
    "ingredient",
    [
        "(vegan) butter",
        'vegan "cheese"',
        "vegan \u201cchicken\u201d strips",
        "vegan \u2018butter\u2019",
        "non\u2011dairy milk",
        "plant\u2013based milk",
        "vegan (unsalted) butter",
        "unsweetened (dairy-free) yogurt",
    ],
)
def test_dietary_check_keeps_main_prefix_handling_accepted_for_vegan(ingredient: str) -> None:
    """REC-04: quotes, brackets, and hyphens act as spaces for safe prefixes outside notes."""
    assert ingredient_violates_diet(ingredient, Diet.VEGAN) is False


@pytest.mark.parametrize(
    "ingredient",
    [
        "rice (vegan), cheddar cheese",
        "vegan butter; chicken",
        "vegan butter + chicken",
        "vegan butter | chicken",
        "vegan butter / chicken",
        "vegan butter & chicken",
        "vegan butter\nchicken",
    ],
)
def test_dietary_check_refuses_foods_across_separators_for_vegan(ingredient: str) -> None:
    """REC-04: , ; / & + | and line breaks keep separating foods for prefixes and notes."""
    assert ingredient_violates_diet(ingredient, Diet.VEGAN) is True
