from app.ai.gemini import GeminiRecipeGenerator
from app.ai.interface import RecipeGenerator
from app.ai.sample import DEFAULT_SAMPLE_PLAN_DELAY_SECONDS, SampleRecipeGenerator


def create_recipe_generator(
    *,
    api_key: str,
    model: str,
    sample_plan_delay_seconds: float = DEFAULT_SAMPLE_PLAN_DELAY_SECONDS,
) -> RecipeGenerator:
    """Choose the sample implementation when GEMINI_API_KEY is empty or blank (GEN-06)."""
    cleaned_key = api_key.strip()
    if not cleaned_key:
        return SampleRecipeGenerator(plan_delay_seconds=sample_plan_delay_seconds)
    return GeminiRecipeGenerator(api_key=cleaned_key, model=model)
