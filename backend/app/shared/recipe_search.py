"""Results of the recipe search tools, shared by the MCP server and the core API that calls it."""

from typing import Annotated

from pydantic import BaseModel, Field

RecipeId = Annotated[str, Field(pattern=r"^[0-9]{1,10}$", description="ID on TheMealDB")]


class RecipeMatch(BaseModel):
    recipe_id: RecipeId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    image_url: Annotated[str, Field(max_length=500)] | None = None


class SearchResult(BaseModel):
    recipes: Annotated[list[RecipeMatch], Field(max_length=10)]


class SourceIngredient(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    measure: Annotated[str, Field(max_length=60)] | None


class SourceRecipe(BaseModel):
    recipe_id: RecipeId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    ingredients: Annotated[list[SourceIngredient], Field(min_length=1, max_length=20)]
    instructions: Annotated[str, Field(min_length=1, max_length=10000)]
    url: str


class RecipeResult(BaseModel):
    recipe: SourceRecipe | None
