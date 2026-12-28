from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import RecipeModel
from app.db.ratings import delete_rating, upsert_rating
from app.db.recipes import (
    delete_recipe_by_id,
    get_recipe_by_id,
    insert_recipe,
    list_recipes_page,
)
from app.shared.schemas import (
    Diet,
    Ingredient,
    Inspiration,
    Rating,
    RatingInput,
    Recipe,
    RecipeContent,
    RecipePage,
    RecipePhoto,
)

MEAL_PLAN_ENTRY_RECIPE_FK = "fk_meal_plan_entries_recipe_id_recipes"
RATING_RECIPE_FK = "fk_ratings_recipe_id_recipes"


class RecipeNotFoundError(Exception):
    """Raised when a recipe does not exist or belongs to another user."""


class RecipeInUseError(Exception):
    """Raised when a recipe cannot be deleted because a meal plan entry references it."""


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def recipe_row_to_schema(row: RecipeModel) -> Recipe:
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
        calories_per_serving=row.calories_per_serving,
        inspired_by=[Inspiration.model_validate(item) for item in row.inspired_by],
        photo=RecipePhoto.model_validate(row.photo) if row.photo is not None else None,
        rating=(
            Rating(
                stars=row.rating.stars,
                comment=row.rating.comment,
                updated_at=ensure_utc(row.rating.updated_at),
            )
            if row.rating is not None
            else None
        ),
        created_at=ensure_utc(row.created_at),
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
    return recipe_row_to_schema(row)


def list_recipes(
    session: Session,
    *,
    user_id: UUID,
    page: int,
    page_size: int,
) -> RecipePage:
    """Return one page of the signed-in user's recipes newest first."""
    rows, total = list_recipes_page(session, user_id=user_id, page=page, page_size=page_size)
    return RecipePage(
        items=[recipe_row_to_schema(row) for row in rows],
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
    return recipe_row_to_schema(row)


def _is_constraint_violation(exc: IntegrityError, constraint_name: str) -> bool:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None) == constraint_name


def delete_recipe(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> None:
    """Delete a recipe owned by user_id, mapping its meal-plan FK to RecipeInUseError."""
    try:
        deleted = delete_recipe_by_id(session, user_id=user_id, recipe_id=recipe_id)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if _is_constraint_violation(exc, MEAL_PLAN_ENTRY_RECIPE_FK):
            raise RecipeInUseError(str(recipe_id)) from None
        raise
    if not deleted:
        raise RecipeNotFoundError(str(recipe_id))


def rate_recipe(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
    payload: RatingInput,
    now: Callable[[], datetime] | None = None,
) -> Rating:
    """Add or replace a rating for one of user_id's recipes, or raise RecipeNotFoundError."""
    clock = now if now is not None else lambda: datetime.now(UTC)
    try:
        row = upsert_rating(
            session,
            user_id=user_id,
            recipe_id=recipe_id,
            stars=payload.stars,
            comment=payload.comment,
            updated_at=clock().astimezone(UTC),
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if _is_constraint_violation(exc, RATING_RECIPE_FK):
            raise RecipeNotFoundError(str(recipe_id)) from None
        raise
    if row is None:
        raise RecipeNotFoundError(str(recipe_id))
    return Rating(
        stars=row.stars,
        comment=row.comment,
        updated_at=ensure_utc(row.updated_at),
    )


def remove_rating(
    session: Session,
    *,
    user_id: UUID,
    recipe_id: UUID,
) -> None:
    """Remove any rating on user_id's recipe; raise RecipeNotFoundError if not owned."""
    owned = delete_rating(session, user_id=user_id, recipe_id=recipe_id)
    session.commit()
    if not owned:
        raise RecipeNotFoundError(str(recipe_id))
