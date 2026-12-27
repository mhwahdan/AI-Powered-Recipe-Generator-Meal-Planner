from app.ai.gemini import GeminiRecipeGenerator
from app.ai.interface import RecipeGenerator
from app.ai.sample import SampleRecipeGenerator


def create_recipe_generator(*, api_key: str, model: str) -> RecipeGenerator:
    """Choose the sample implementation when GEMINI_API_KEY is empty or blank (GEN-06)."""
    cleaned_key = api_key.strip()
    if not cleaned_key:
        return SampleRecipeGenerator()
    return GeminiRecipeGenerator(api_key=cleaned_key, model=model)
