from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.db.models import RecipeModel
from app.db.recipes import (
    delete_recipe_by_id,
    get_recipe_by_id,
    insert_recipe,
    list_recipes_page,
)
from app.shared.schemas import Diet, Ingredient, Recipe, RecipeContent, RecipePage


class RecipeNotFoundError(Exception):
    """Raised when a recipe does not exist or belongs to another user."""


def _to_recipe(row: RecipeModel) -> Recipe:
    created_at = row.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    else:
        created_at = created_at.astimezone(UTC)

    return Recipe(
        id=row.id,
        title=row.title,
        instructions=row.instructions,
        ingredients=[
            Ingredient(name=ingredient.name, quantity=ingredient.quantity)
            for ingredient in row.ingredients
        ],
        dietary_tags=[Diet(tag) for tag in row.dietary_tags],
        servings=row.servings,
        total_minutes=row.total_minutes,
        rating=None,
        created_at=created_at,
    )


def save_recipe(
    session: Session,
    *,
    user_id: UUID,
    content: RecipeContent,
    now: Callable[[], datetime] | None = None,
) -> Recipe:
    """Save a validated recipe for user_id in a single transaction."""
    clock = now if now is not None else lambda: datetime.now(UTC)
    row = insert_recipe(
        session,
        recipe_id=uuid4(),
        user_id=user_id,
        content=content,
        created_at=clock().astimezone(UTC),
    )
    session.commit()
    return _to_recipe(row)


def list_recipes(
    session: Session,
    *,
    user_id: UUID,
    page: int,
    page_size: int,
) -> RecipePage:
    """Return one page of the signed-in user's recipes newest first."""
    offset = (page - 1) * page_size
    rows, total = list_recipes_page(session, user_id=user_id, offset=offset, limit=page_size)
    return RecipePage(
        items=[_to_recipe(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


def get_recipe(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> Recipe:
    """Return a single recipe owned by user_id, or raise RecipeNotFoundError."""
    row = get_recipe_by_id(session, user_id=user_id, recipe_id=recipe_id)
    if row is None:
        raise RecipeNotFoundError(str(recipe_id))
    return _to_recipe(row)


def delete_recipe(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> None:
    """Delete a recipe owned by user_id in one statement, or raise RecipeNotFoundError."""
    deleted = delete_recipe_by_id(session, user_id=user_id, recipe_id=recipe_id)
    session.commit()
    if not deleted:
        raise RecipeNotFoundError(str(recipe_id))
