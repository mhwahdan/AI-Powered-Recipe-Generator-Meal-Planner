"""MCP client used by the core API to fetch real recipes as inspiration (MCP-06, MCP-12)."""

import asyncio
import logging
from collections.abc import Sequence

from mcp import Client
from pydantic import ValidationError

from app.api.settings import DEFAULT_RECIPE_SEARCH_TIMEOUT_SECONDS
from app.shared.recipe_search import RecipeMatch, RecipeResult, SearchResult, SourceRecipe
from app.shared.schemas import MAX_INSPIRATION_ITEMS, Inspiration

logger = logging.getLogger(__name__)

MAX_SEARCH_INGREDIENTS = 2


def _first_distinct_ingredients(ingredients: Sequence[str]) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()
    for raw in ingredients:
        cleaned = raw.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        selected.append(cleaned)
        if len(selected) >= MAX_SEARCH_INGREDIENTS:
            break
    return selected


def _rank_recipe_ids(search_lists: Sequence[Sequence[RecipeMatch]]) -> list[str]:
    # search_recipes returns only (recipe_id, title) summaries, not full ingredient lists.
    # Fetching all up-to-20 candidates via get_recipe would exceed the 6-second limit and go
    # against picking the top 3 before loading details (MCP-06). Instead, rank by how many of
    # the two ingredient searches returned a recipe (more shared searched ingredients first),
    # then by earliest result position, earliest search index, and recipe_id for a fixed order.
    stats: dict[str, tuple[int, int, int]] = {}
    for search_idx, matches in enumerate(search_lists):
        seen_in_search: set[str] = set()
        for pos, match in enumerate(matches):
            recipe_id = match.recipe_id
            if recipe_id in seen_in_search:
                continue
            seen_in_search.add(recipe_id)
            if recipe_id in stats:
                hit_count, best_pos, best_search_idx = stats[recipe_id]
                stats[recipe_id] = (
                    hit_count + 1,
                    min(best_pos, pos),
                    min(best_search_idx, search_idx),
                )
            else:
                stats[recipe_id] = (1, pos, search_idx)

    ranked = sorted(
        stats.items(),
        key=lambda item: (-item[1][0], item[1][1], item[1][2], item[0]),
    )
    return [recipe_id for recipe_id, _meta in ranked[:MAX_INSPIRATION_ITEMS]]


async def search_inspiration_recipes(
    server_url: str,
    ingredients: Sequence[str],
    *,
    timeout_seconds: float = DEFAULT_RECIPE_SEARCH_TIMEOUT_SECONDS,
) -> tuple[list[SourceRecipe], list[Inspiration]]:
    """Search the MCP server for up to 3 complete recipes within one total time limit.

    Never raises on server, tool, format, or timeout failures; logs one warning without user
    text and returns whatever complete recipes finished before the limit (or empty lists).
    Request cancellation (asyncio.CancelledError) still propagates normally.
    """
    resolved_url = server_url.strip()
    if not resolved_url:
        return [], []
    targets = _first_distinct_ingredients(ingredients)
    if not targets:
        return [], []

    top_ids: list[str] = []
    fetched: dict[str, tuple[SourceRecipe, Inspiration]] = {}
    failure_reason: str | None = None

    def record_failure(reason: str) -> None:
        nonlocal failure_reason
        if failure_reason is None:
            failure_reason = reason

    async def call_search(client: Client, ingredient: str) -> list[RecipeMatch]:
        try:
            result = await client.call_tool("search_recipes", {"ingredient": ingredient})
        except Exception as exc:
            record_failure(type(exc).__name__)
            return []
        if result.is_error or not isinstance(result.structured_content, dict):
            record_failure("tool_error" if result.is_error else "invalid_response")
            return []
        try:
            parsed = SearchResult.model_validate(result.structured_content)
        except ValidationError:
            record_failure("invalid_response")
            return []
        return list(parsed.recipes)

    async def fetch_detail(client: Client, recipe_id: str) -> None:
        try:
            result = await client.call_tool("get_recipe", {"recipe_id": recipe_id})
        except Exception as exc:
            record_failure(type(exc).__name__)
            return
        if result.is_error or not isinstance(result.structured_content, dict):
            record_failure("tool_error" if result.is_error else "invalid_response")
            return
        try:
            parsed = RecipeResult.model_validate(result.structured_content)
        except ValidationError:
            record_failure("invalid_response")
            return
        recipe = parsed.recipe
        if recipe is None or recipe.recipe_id != recipe_id:
            if recipe is not None:
                record_failure("invalid_response")
            return
        try:
            inspiration = Inspiration(
                source_id=recipe.recipe_id,
                title=recipe.title,
                url=recipe.url,
            )
        except ValidationError:
            record_failure("invalid_response")
            return
        # Save immediately so complete recipes that arrived before a timeout are kept (MCP-06).
        fetched[recipe_id] = (recipe, inspiration)

    try:
        # One deadline covers connecting, both concurrent searches, ranking, and all detail calls.
        async with asyncio.timeout(timeout_seconds), Client(resolved_url) as client:
            search_lists = await asyncio.gather(*(call_search(client, item) for item in targets))
            top_ids = _rank_recipe_ids(search_lists)
            if top_ids:
                await asyncio.gather(*(fetch_detail(client, rid) for rid in top_ids))
    except TimeoutError:
        record_failure("timeout")
    except Exception as exc:
        record_failure(type(exc).__name__)

    recipes = [fetched[rid][0] for rid in top_ids if rid in fetched]
    inspired_by = [fetched[rid][1] for rid in top_ids if rid in fetched]
    if failure_reason is not None or not recipes:
        logger.warning(
            "Recipe search degraded (reason=%s, found=%d)",
            failure_reason or "empty",
            len(recipes),
        )
    else:
        logger.info("Recipe search completed (found=%d)", len(recipes))
    return recipes, inspired_by
