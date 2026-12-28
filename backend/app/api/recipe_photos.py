"""Finds a photo of a similar real dish for each generated recipe (IMG-01 to IMG-04)."""

import asyncio
import logging
from collections.abc import Sequence

from mcp import Client
from pydantic import BaseModel, ValidationError

from app.ai.dietary import ingredients_pass_dietary_check, normalize_tokens, word_forms
from app.shared.recipe_search import RecipeMatch, RecipeResult, SearchResult
from app.shared.schemas import RecipeContent, RecipePhoto

logger = logging.getLogger(__name__)

MIN_SEARCH_SECONDS = 0.1
MAX_SEARCHES_PER_RECIPE = 3
MAX_CANDIDATES_PER_RECIPE = 3

# Words that say nothing about what is on the plate.
_WEAK_TITLE_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "baked",
        "bowl",
        "classic",
        "creamy",
        "dish",
        "easy",
        "fresh",
        "fried",
        "grilled",
        "healthy",
        "hearty",
        "herb",
        "homemade",
        "hot",
        "in",
        "light",
        "of",
        "on",
        "or",
        "pan",
        "quick",
        "recipe",
        "roast",
        "roasted",
        "simple",
        "spiced",
        "spicy",
        "style",
        "the",
        "to",
        "warm",
        "with",
    }
)
_STAPLES = frozenset(
    {
        "basil",
        "broth",
        "butter",
        "cilantro",
        "cumin",
        "flour",
        "garlic",
        "herb",
        "honey",
        "juice",
        "milk",
        "oil",
        "onion",
        "oregano",
        "paprika",
        "parsley",
        "pepper",
        "powder",
        "salt",
        "sauce",
        "spice",
        "stock",
        "sugar",
        "thyme",
        "vinegar",
        "water",
    }
)


def _strong_words(text: str) -> set[str]:
    return {word for word in normalize_tokens(text) if len(word) > 2} - _WEAK_TITLE_WORDS


def _shared_words(title: str, other: str) -> list[str]:
    """Return the title's strong words that also appear in the other text, in title order."""
    other_words = _strong_words(other)
    strong = _strong_words(title)
    return [
        word
        for word in dict.fromkeys(normalize_tokens(title))
        if word in strong and any(word_forms(word) & word_forms(item) for item in other_words)
    ]


def _search_terms(recipe: RecipeContent) -> list[str]:
    """Pick the main ingredients: those named in the title first, then those that aren't staples."""
    in_title: list[str] = []
    others: list[str] = []
    for ingredient in recipe.ingredients:
        name = ingredient.name.strip()
        if not name or len(name) > 60 or not name.isprintable():
            continue
        shared = _shared_words(recipe.title, name)
        is_staple = any(word_forms(word) & _STAPLES for word in normalize_tokens(name))
        if shared and not is_staple:
            # TheMealDB knows "salmon" but not "salmon fillet", so search for the title's word.
            in_title.append(" ".join(shared))
        elif not is_staple:
            others.append(name)
    terms = {term.casefold(): term for term in [*in_title, *others]}
    return list(terms.values())[:MAX_SEARCHES_PER_RECIPE]


def _rank_candidates(
    recipe: RecipeContent, search_lists: Sequence[Sequence[RecipeMatch]]
) -> list[RecipeMatch]:
    """Order dishes by shared title words, then by how many searches found them."""
    found: dict[str, RecipeMatch] = {}
    hits: dict[str, int] = {}
    for matches in search_lists:
        for match in matches:
            found.setdefault(match.recipe_id, match)
            hits[match.recipe_id] = hits.get(match.recipe_id, 0) + 1
    scored = [
        (len(_shared_words(recipe.title, match.title)), hits[recipe_id], match)
        for recipe_id, match in found.items()
        if match.image_url
    ]
    ranked = sorted(
        (item for item in scored if item[0] > 0),
        key=lambda item: (-item[0], -item[1], item[2].recipe_id),
    )
    return [match for _shared, _hits, match in ranked]


async def _call_tool[T: BaseModel](
    client: Client, name: str, arguments: dict[str, str], answer: type[T]
) -> T | None:
    try:
        result = await client.call_tool(name, arguments)
        if result.is_error or not isinstance(result.structured_content, dict):
            return None
        return answer.model_validate(result.structured_content)
    except Exception as exc:
        logger.warning("Photo search call failed tool=%s reason=%s", name, type(exc).__name__)
        return None


async def _pick_photo(
    client: Client, recipe: RecipeContent, candidates: Sequence[RecipeMatch], used: set[str]
) -> RecipePhoto | None:
    """Return the first unused candidate whose real ingredients suit the recipe's diets."""
    unused = [match for match in candidates if match.recipe_id not in used]
    for match in unused[:MAX_CANDIDATES_PER_RECIPE]:
        answer = await _call_tool(
            client, "get_recipe", {"recipe_id": match.recipe_id}, RecipeResult
        )
        source = answer.recipe if answer is not None else None
        if source is None or source.recipe_id != match.recipe_id:
            continue
        names = [source.title, *(ingredient.name for ingredient in source.ingredients)]
        if not ingredients_pass_dietary_check(names, recipe.dietary_tags):
            continue
        try:
            photo = RecipePhoto(title=source.title, url=source.url, image_url=match.image_url or "")
        except ValidationError:
            continue
        used.add(match.recipe_id)
        return photo
    return None


async def add_similar_photos(
    server_url: str,
    recipes: Sequence[RecipeContent],
    *,
    timeout_seconds: float,
) -> list[RecipeContent]:
    """Return the recipes, each with a photo of a similar dish when one is found in time.

    Never raises on search failures: a recipe without a photo is still a good recipe (IMG-04).
    """
    photos: list[RecipePhoto | None] = [None] * len(recipes)
    if not server_url.strip() or timeout_seconds < MIN_SEARCH_SECONDS:
        return list(recipes)
    terms = [_search_terms(recipe) for recipe in recipes]
    all_terms = list(dict.fromkeys(term.casefold() for group in terms for term in group))

    try:
        async with asyncio.timeout(timeout_seconds), Client(server_url.strip()) as client:
            answers = await asyncio.gather(
                *(
                    _call_tool(client, "search_recipes", {"ingredient": term}, SearchResult)
                    for term in all_terms
                )
            )
            found = {
                term: answer.recipes if answer is not None else []
                for term, answer in zip(all_terms, answers, strict=True)
            }
            used: set[str] = set()
            for index, recipe in enumerate(recipes):
                candidates = _rank_candidates(
                    recipe, [found[term.casefold()] for term in terms[index]]
                )
                photos[index] = await _pick_photo(client, recipe, candidates, used)
    except TimeoutError:
        logger.warning("Photo search stopped (reason=timeout)")
    except Exception as exc:
        logger.warning("Photo search stopped (reason=%s)", type(exc).__name__)

    logger.info(
        "Photo search finished (recipes=%d, photos=%d)",
        len(recipes),
        sum(photo is not None for photo in photos),
    )
    return [
        recipe.model_copy(update={"photo": photo})
        for recipe, photo in zip(recipes, photos, strict=True)
    ]
