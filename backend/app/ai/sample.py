from app.ai.dietary import (
    normalize_tokens,
    recipe_passes_dietary_check,
    tokens_contain_phrase,
)
from app.ai.interface import AiInvalidResponseError
from app.ai.sample_data import SAMPLE_RECIPES, SampleRecipe
from app.shared.schemas import GenerateRecipesRequest, Ingredient, RecipeContent


def _count_matching_ingredients(
    requested_phrases: list[list[str]],
    sample: SampleRecipe,
) -> int:
    ingredient_tokens = [normalize_tokens(name) for name, _quantity in sample.ingredients]
    matches = 0
    for phrase in requested_phrases:
        if any(tokens_contain_phrase(tokens, phrase) for tokens in ingredient_tokens):
            matches += 1
    return matches


class SampleRecipeGenerator:
    """Returns deterministic fixed recipes for 2 servings when no Gemini key is configured."""

    async def generate_recipes(self, request: GenerateRecipesRequest) -> list[RecipeContent]:
        required_diets = set(request.dietary_preferences)
        requested_phrases: list[list[str]] = []
        seen_phrases: set[tuple[str, ...]] = set()
        for raw in request.ingredients:
            tokens = normalize_tokens(raw)
            key = tuple(tokens)
            if tokens and key not in seen_phrases:
                seen_phrases.add(key)
                requested_phrases.append(tokens)

        scored: list[tuple[int, int, SampleRecipe]] = []
        for index, sample in enumerate(SAMPLE_RECIPES):
            if not required_diets.issubset(sample.dietary_tags):
                continue
            score = _count_matching_ingredients(requested_phrases, sample)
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
