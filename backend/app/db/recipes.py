from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.db.models import RecipeIngredientModel, RecipeModel
from app.shared.schemas import RecipeContent


def insert_recipe(
    session: Session,
    *,
    recipe_id: UUID,
    user_id: UUID,
    content: RecipeContent,
    created_at: datetime,
) -> RecipeModel:
    """Add a recipe and its ordered ingredients to the current transaction and flush."""
    recipe = RecipeModel(
        id=recipe_id,
        user_id=user_id,
        title=content.title,
        instructions=content.instructions,
        dietary_tags=[tag.value for tag in content.dietary_tags],
        servings=content.servings,
        total_minutes=content.total_minutes,
        created_at=created_at,
        ingredients=[
            RecipeIngredientModel(
                position=position,
                name=ingredient.name,
                quantity=ingredient.quantity,
            )
            for position, ingredient in enumerate(content.ingredients, start=1)
        ],
    )
    session.add(recipe)
    session.flush()
    return recipe


def get_recipe_by_id(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> RecipeModel | None:
    """Fetch a single recipe belonging to user_id with ingredients loaded in order."""
    stmt = (
        select(RecipeModel)
        .options(selectinload(RecipeModel.ingredients))
        .where(RecipeModel.id == recipe_id, RecipeModel.user_id == user_id)
    )
    return session.execute(stmt).scalar_one_or_none()


def list_recipes_page(
    session: Session,
    *,
    user_id: UUID,
    offset: int,
    limit: int,
) -> tuple[list[RecipeModel], int]:
    """Return one page of recipes newest-first (id ASC tie-break) in a fixed query count."""
    total_stmt = select(func.count()).select_from(RecipeModel).where(RecipeModel.user_id == user_id)
    total = int(session.execute(total_stmt).scalar_one())
    if total == 0 or offset >= total:
        return [], total

    rows_stmt = (
        select(RecipeModel)
        .options(selectinload(RecipeModel.ingredients))
        .where(RecipeModel.user_id == user_id)
        .order_by(RecipeModel.created_at.desc(), RecipeModel.id.asc())
        .limit(limit)
        .offset(offset)
    )
    rows = list(session.execute(rows_stmt).scalars().all())
    return rows, total


def delete_recipe_by_id(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> bool:
    """Delete one recipe in a single statement scoped to both recipe_id and user_id."""
    stmt = (
        delete(RecipeModel)
        .where(RecipeModel.id == recipe_id, RecipeModel.user_id == user_id)
        .returning(RecipeModel.id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None
