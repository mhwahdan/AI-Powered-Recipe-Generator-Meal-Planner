"""Client for TheMealDB's official API (MCP-04).

Everything it sends back is untrusted: the size is limited, the shape is checked, and every text
is cleaned and cut before it leaves this module.
"""

import asyncio
import json
import logging
import unicodedata

import httpx2

from app.recipe_tools.settings import RecipeToolsSettings
from app.shared.recipe_search import RecipeMatch, SourceIngredient, SourceRecipe
from app.shared.schemas import validate_photo_url

logger = logging.getLogger(__name__)

MAX_ANSWER_BYTES = 1_000_000
MAX_MATCHES = 10
INGREDIENT_SLOTS = 20
RECIPE_PAGE_URL = "https://www.themealdb.com/meal/"


class MealDbError(Exception):
    """A failed call. The message is safe to show: it never has the key, the address or details."""


class MealDbTimeoutError(MealDbError):
    def __init__(self) -> None:
        super().__init__("TheMealDB took too long to answer.")


class MealDbUnavailableError(MealDbError):
    def __init__(self) -> None:
        super().__init__("TheMealDB isn't available right now.")


class MealDbInvalidAnswerError(MealDbError):
    def __init__(self) -> None:
        super().__init__("TheMealDB sent an answer that can't be used.")


class MealDbClient:
    def __init__(self, settings: RecipeToolsSettings) -> None:
        self._base_url = f"{settings.mealdb_url}/{settings.mealdb_api_key}"
        self._timeout_seconds = settings.timeout_seconds

    async def search(self, ingredient: str) -> list[RecipeMatch]:
        """Return up to 10 recipes that use a main ingredient (MCP-02)."""
        meals = await self._get_meals("filter.php", ingredient)
        matches = [match for meal in meals if (match := _to_match(meal)) is not None]
        if meals and not matches:
            raise MealDbInvalidAnswerError
        return matches[:MAX_MATCHES]

    async def get(self, recipe_id: str) -> SourceRecipe | None:
        """Return one recipe in full, or None if the ID doesn't exist (MCP-03)."""
        meals = await self._get_meals("lookup.php", recipe_id)
        return _to_recipe(meals[0], recipe_id) if meals else None

    async def _get_meals(self, endpoint: str, value: str) -> list[object]:
        try:
            # One limit for the whole call. HTTP timeouts alone start again with every byte.
            async with asyncio.timeout(self._timeout_seconds):
                body = await self._download(endpoint, value)
            return _parse_meals(body)
        # "from None" matters: the original errors can contain the address with the key.
        except (TimeoutError, httpx2.TimeoutException):
            logger.warning("TheMealDB call failed endpoint=%s reason=timeout", endpoint)
            raise MealDbTimeoutError from None
        except httpx2.HTTPError as exc:
            logger.warning(
                "TheMealDB call failed endpoint=%s reason=%s", endpoint, type(exc).__name__
            )
            raise MealDbUnavailableError from None
        except MealDbError as exc:
            logger.warning(
                "TheMealDB call failed endpoint=%s reason=%s", endpoint, type(exc).__name__
            )
            raise

    async def _download(self, endpoint: str, value: str) -> bytes:
        # Without compression, the bytes that we count are all the bytes there are.
        headers = {"Accept-Encoding": "identity"}
        async with (
            httpx2.AsyncClient(timeout=self._timeout_seconds, follow_redirects=False) as client,
            client.stream(
                "GET", f"{self._base_url}/{endpoint}", params={"i": value}, headers=headers
            ) as response,
        ):
            if response.status_code != 200:
                raise MealDbUnavailableError
            body = bytearray()
            async for chunk in response.aiter_raw():
                body += chunk
                if len(body) > MAX_ANSWER_BYTES:
                    raise MealDbInvalidAnswerError
            return bytes(body)


def _parse_meals(body: bytes) -> list[object]:
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        raise MealDbInvalidAnswerError from None
    if not isinstance(answer, dict) or "meals" not in answer:
        raise MealDbInvalidAnswerError
    meals = answer["meals"]
    if meals is None:  # TheMealDB's way to say that nothing was found.
        return []
    if not isinstance(meals, list):
        raise MealDbInvalidAnswerError
    return meals


def _to_match(meal: object) -> RecipeMatch | None:
    if not isinstance(meal, dict):
        return None
    recipe_id = meal.get("idMeal")
    title = _clean_line(meal.get("strMeal"), 200)
    if not _is_recipe_id(recipe_id) or not title:
        return None
    return RecipeMatch(
        recipe_id=str(recipe_id),
        title=title,
        image_url=_to_image_url(meal.get("strMealThumb")),
    )


def _to_recipe(meal: object, recipe_id: str) -> SourceRecipe:
    if not isinstance(meal, dict) or meal.get("idMeal") != recipe_id:
        raise MealDbInvalidAnswerError
    title = _clean_line(meal.get("strMeal"), 200)
    instructions = _clean_text(meal.get("strInstructions"), 10000)
    ingredients = [
        SourceIngredient(name=name, measure=_clean_line(meal.get(f"strMeasure{slot}"), 60) or None)
        for slot in range(1, INGREDIENT_SLOTS + 1)
        if (name := _clean_line(meal.get(f"strIngredient{slot}"), 100))
    ]
    if not title or not instructions or not ingredients:
        raise MealDbInvalidAnswerError
    return SourceRecipe(
        recipe_id=recipe_id,
        title=title,
        ingredients=ingredients,
        instructions=instructions,
        url=f"{RECIPE_PAGE_URL}{recipe_id}",
    )


def _to_image_url(value: object) -> str | None:
    """Keep the photo only if it is a plain link to TheMealDB's own pictures (IMG-03)."""
    try:
        checked = validate_photo_url(value)
    except ValueError:
        return None
    return checked if isinstance(checked, str) and len(checked) <= 500 else None


def _is_recipe_id(value: object) -> bool:
    return isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10


def _clean_text(value: object, max_length: int) -> str:
    """Drop control characters except line breaks, and cut the text to a maximum length."""
    if not isinstance(value, str):
        return ""
    lines = value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    kept = "".join(char for char in lines if char == "\n" or unicodedata.category(char)[0] != "C")
    return kept.strip()[:max_length].strip()


def _clean_line(value: object, max_length: int) -> str:
    """Clean a text that belongs on one line."""
    return " ".join(_clean_text(value, max_length).split())
