from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, joinedload

from app.db.models import RecipeIngredientModel, RecipeModel
from app.db.pagination import paginate_query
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
        calories_per_serving=content.calories_per_serving,
        inspired_by=[item.model_dump(mode="json") for item in content.inspired_by],
        photo=content.photo.model_dump(mode="json") if content.photo is not None else None,
        created_at=created_at,
        ingredients=[
            RecipeIngredientModel(
                position=position,
                name=ingredient.name,
                quantity=ingredient.quantity,
            )
            for position, ingredient in enumerate(content.ingredients, start=1)
        ],
        rating=None,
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
    # Load recipe, ingredients, and rating in one statement so a concurrent delete between
    # READ COMMITTED snapshots cannot return a recipe with missing ingredients or rating.
    stmt = (
        select(RecipeModel)
        .options(joinedload(RecipeModel.ingredients), joinedload(RecipeModel.rating))
        .where(RecipeModel.id == recipe_id, RecipeModel.user_id == user_id)
    )
    return session.execute(stmt).unique().scalar_one_or_none()


def list_recipes_page(
    session: Session,
    *,
    user_id: UUID,
    page: int,
    page_size: int,
) -> tuple[list[RecipeModel], int]:
    """Return one page of recipes newest-first (id ASC tie-break) in a fixed query count."""
    count_stmt = select(func.count()).select_from(RecipeModel).where(RecipeModel.user_id == user_id)
    # Load recipes, ingredients, and ratings in one statement (same READ COMMITTED snapshot);
    # SQLAlchemy wraps LIMIT/OFFSET in a subquery so pagination still counts recipes.
    rows_stmt = (
        select(RecipeModel)
        .options(joinedload(RecipeModel.ingredients), joinedload(RecipeModel.rating))
        .where(RecipeModel.user_id == user_id)
        .order_by(RecipeModel.created_at.desc(), RecipeModel.id.asc())
    )
    return paginate_query(
        session,
        count_stmt=count_stmt,
        rows_stmt=rows_stmt,
        page=page,
        page_size=page_size,
    )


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
