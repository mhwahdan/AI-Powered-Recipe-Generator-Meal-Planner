"""MCP server `recipe-search`: searches real recipes on TheMealDB (step 6, decision 0009)."""

import logging
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AfterValidator, Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.recipe_tools.mealdb import MealDbClient, MealDbError
from app.recipe_tools.settings import RecipeToolsSettings, get_recipe_tools_settings
from app.shared.logging import configure_app_logging
from app.shared.recipe_search import RecipeId, RecipeResult, SearchResult

# Names under which the server may be called. Any other Host header is refused, so that a website
# can't reach it through the browser of somebody who runs it locally.
ALLOWED_HOSTS = ["recipe-search:8000", "localhost:*", "127.0.0.1:*"]


def _clean_ingredient(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("The ingredient must not be empty.")
    if not cleaned.isprintable():
        raise ValueError("The ingredient must not contain control characters.")
    return cleaned


IngredientName = Annotated[
    str,
    Field(min_length=1, max_length=60, description="One main ingredient, for example chicken"),
    AfterValidator(_clean_ingredient),
]


def create_app(settings: RecipeToolsSettings | None = None) -> Starlette:
    configure_app_logging()
    # The HTTP library logs every address at INFO level, and ours contains the key (MCP-05).
    for name in ("httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    mealdb = MealDbClient(settings or get_recipe_tools_settings())
    # log_level=None: the package must not change the log settings of the whole process.
    server = MCPServer("recipe-search", log_level=None)

    @server.tool(description="Find up to 10 real recipes that use a main ingredient.")
    async def search_recipes(ingredient: IngredientName) -> SearchResult:
        try:
            return SearchResult(recipes=await mealdb.search(ingredient))
        except MealDbError as exc:
            raise ToolError(str(exc)) from None

    @server.tool(description="Get one real recipe in full, or null if the ID doesn't exist.")
    async def get_recipe(recipe_id: RecipeId) -> RecipeResult:
        try:
            return RecipeResult(recipe=await mealdb.get(recipe_id))
        except MealDbError as exc:
            raise ToolError(str(exc)) from None

    # Stateless: no session is kept in memory, so any copy of the server can answer any request.
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=ALLOWED_HOSTS),
    )
    app.routes.append(Route("/health", _health))
    return app


async def _health(_request: Request) -> Response:
    return JSONResponse({"status": "ok"})
