import hashlib
import json
import logging
import unicodedata

import redis
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.ai.dietary import recipe_passes_dietary_check
from app.api.daily_limit import RedisUnavailableError
from app.shared.schemas import (
    MAX_INSPIRATION_ITEMS,
    GeneratedRecipes,
    GenerateRecipesRequest,
    Inspiration,
    RecipeContent,
)

logger = logging.getLogger(__name__)

RECIPE_CACHE_KEY_PREFIX = "recipe_cache:"
RECIPE_CACHE_VERSION = 4
RECIPE_CACHE_TTL_SECONDS = 24 * 60 * 60


def normalize_text_for_cache(raw: str) -> str:
    """Unicode-normalize (NFKC), lowercase, and collapse internal whitespace."""
    return " ".join(unicodedata.normalize("NFKC", raw).lower().split())


def build_recipe_cache_key(request: GenerateRecipesRequest, *, model: str) -> str:
    """Return a SHA-256 Redis key over the canonical request fields (never raw text or user ID)."""
    normalized_ingredients = sorted(
        {normalize_text_for_cache(item) for item in request.ingredients}
    )
    normalized_preferences = sorted({diet.value for diet in request.dietary_preferences})
    canonical = {
        "v": RECIPE_CACHE_VERSION,
        "model": model.strip(),
        "ingredients": normalized_ingredients,
        "dietary_preferences": normalized_preferences,
        "notes": normalize_text_for_cache(request.notes or ""),
        "servings": request.servings,
        "count": request.count,
    }
    encoded = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"{RECIPE_CACHE_KEY_PREFIX}{digest}"


def _parse_and_validate_cached(
    raw: str,
    request: GenerateRecipesRequest,
) -> GeneratedRecipes | None:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("v") != RECIPE_CACHE_VERSION:
        return None
    raw_recipes = payload.get("recipes")
    if not isinstance(raw_recipes, list) or not (1 <= len(raw_recipes) <= request.count):
        return None
    raw_inspired_by = payload.get("inspired_by")
    if not isinstance(raw_inspired_by, list) or len(raw_inspired_by) > MAX_INSPIRATION_ITEMS:
        return None

    expected_diets = set(request.dietary_preferences)
    ordered_diets = list(request.dietary_preferences)
    validated: list[RecipeContent] = []
    for item in raw_recipes:
        if not isinstance(item, dict):
            return None
        try:
            recipe = RecipeContent.model_validate(item)
        except ValidationError:
            return None
        if recipe.servings != request.servings:
            return None
        if set(recipe.dietary_tags) != expected_diets:
            return None
        if not recipe_passes_dietary_check(recipe, ordered_diets):
            return None
        validated.append(recipe.model_copy(update={"dietary_tags": ordered_diets}))

    validated_inspired_by: list[Inspiration] = []
    for item in raw_inspired_by:
        if not isinstance(item, dict):
            return None
        try:
            validated_inspired_by.append(Inspiration.model_validate(item))
        except ValidationError:
            return None

    return GeneratedRecipes(recipes=validated, inspired_by=validated_inspired_by)


class RecipeCache:
    """Stores complete successful recipe generation answers in Redis for 24 hours (SAVE-01)."""

    def __init__(
        self,
        client: redis.Redis,
        *,
        ttl_seconds: int = RECIPE_CACHE_TTL_SECONDS,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError(f"ttl_seconds must be positive, got {ttl_seconds}.")
        self._client = client
        self._ttl_seconds = ttl_seconds

    def get(self, request: GenerateRecipesRequest, *, model: str) -> GeneratedRecipes | None:
        """Read and validate a cached recipe result; return None on miss or invalid entry."""
        key = build_recipe_cache_key(request, model=model)
        try:
            raw = self._client.get(key)
        except (RedisError, OSError) as exc:
            raise RedisUnavailableError(type(exc).__name__) from None
        if raw is None or not isinstance(raw, str):
            return None

        result = _parse_and_validate_cached(raw, request)
        if result is None:
            logger.warning("Ignoring invalid or outdated recipe cache entry")
            return None
        logger.info("Recipe cache hit model=%s count=%d", model.strip(), len(result.recipes))
        return result

    def set(
        self,
        request: GenerateRecipesRequest,
        *,
        model: str,
        result: GeneratedRecipes,
    ) -> None:
        """Persist a non-empty validated recipe result in Redis with a 24-hour expiry."""
        if not result.recipes:
            return
        key = build_recipe_cache_key(request, model=model)
        payload = json.dumps(
            {
                "v": RECIPE_CACHE_VERSION,
                "recipes": [recipe.model_dump(mode="json") for recipe in result.recipes],
                "inspired_by": [item.model_dump(mode="json") for item in result.inspired_by],
            },
            ensure_ascii=False,
        )
        try:
            self._client.set(key, payload, ex=self._ttl_seconds)
        except (RedisError, OSError) as exc:
            raise RedisUnavailableError(type(exc).__name__) from None
