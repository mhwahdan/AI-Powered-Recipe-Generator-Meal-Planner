from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, joinedload

from app.db.models import MealPlanEntryModel, MealPlanModel
from app.db.pagination import paginate_query


@dataclass(frozen=True)
class MealPlanEntryContext:
    entry_id: UUID
    plan_id: UUID
    title: str
    description: str
    dietary_preferences: list[str]
    servings: int
    calories_per_serving: int | None
    recipe_id: UUID | None


def list_meal_plans_page(
    session: Session,
    *,
    user_id: UUID,
    page: int,
    page_size: int,
) -> tuple[list[MealPlanModel], int]:
    """Return one page of plans newest-first (id ASC tie-break) without loading entries."""
    count_stmt = (
        select(func.count()).select_from(MealPlanModel).where(MealPlanModel.user_id == user_id)
    )
    rows_stmt = (
        select(MealPlanModel)
        .where(MealPlanModel.user_id == user_id)
        .order_by(MealPlanModel.created_at.desc(), MealPlanModel.id.asc())
    )
    return paginate_query(
        session,
        count_stmt=count_stmt,
        rows_stmt=rows_stmt,
        page=page,
        page_size=page_size,
    )


def get_meal_plan_by_id(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
) -> MealPlanModel | None:
    """Fetch one meal plan owned by user_id with its entries sorted by day and meal."""
    # Load plan and entries in one statement so a concurrent delete between two
    # READ COMMITTED snapshots cannot return a plan with missing entries.
    stmt = (
        select(MealPlanModel)
        .options(joinedload(MealPlanModel.entries))
        .where(MealPlanModel.id == plan_id, MealPlanModel.user_id == user_id)
    )
    return session.execute(stmt).unique().scalar_one_or_none()


def delete_meal_plan_by_id(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
) -> bool:
    """Delete one meal plan in a single statement scoped to both plan_id and user_id."""
    stmt = (
        delete(MealPlanModel)
        .where(MealPlanModel.id == plan_id, MealPlanModel.user_id == user_id)
        .returning(MealPlanModel.id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def get_meal_plan_entry_for_user(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
) -> MealPlanEntryContext | None:
    """Fetch fresh entry and plan fields verifying plan, entry, and user together."""
    stmt = (
        select(
            MealPlanEntryModel.id,
            MealPlanEntryModel.meal_plan_id,
            MealPlanEntryModel.title,
            MealPlanEntryModel.description,
            MealPlanModel.dietary_preferences,
            MealPlanModel.servings,
            MealPlanEntryModel.calories_per_serving,
            MealPlanEntryModel.recipe_id,
        )
        .join(MealPlanModel, MealPlanEntryModel.meal_plan_id == MealPlanModel.id)
        .where(
            MealPlanEntryModel.id == entry_id,
            MealPlanEntryModel.meal_plan_id == plan_id,
            MealPlanModel.user_id == user_id,
        )
    )
    row = session.execute(stmt).one_or_none()
    if row is None:
        return None
    return MealPlanEntryContext(
        entry_id=row.id,
        plan_id=row.meal_plan_id,
        title=row.title,
        description=row.description,
        dietary_preferences=list(row.dietary_preferences),
        servings=row.servings,
        calories_per_serving=row.calories_per_serving,
        recipe_id=row.recipe_id,
    )


def link_recipe_to_entry_if_empty(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
    recipe_id: UUID,
) -> bool:
    """Conditionally link recipe_id only when the entry belongs to user/plan and has no recipe."""
    stmt = (
        update(MealPlanEntryModel)
        .where(
            MealPlanEntryModel.id == entry_id,
            MealPlanEntryModel.meal_plan_id == plan_id,
            MealPlanEntryModel.recipe_id.is_(None),
            MealPlanEntryModel.meal_plan_id == MealPlanModel.id,
            MealPlanModel.user_id == user_id,
        )
        .values(recipe_id=recipe_id)
        .returning(MealPlanEntryModel.id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def unlink_meal_plan_entry_recipe(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
) -> bool:
    """Clear recipe_id on an entry scoped to user, plan, and entry (True even if already NULL)."""
    stmt = (
        update(MealPlanEntryModel)
        .where(
            MealPlanEntryModel.id == entry_id,
            MealPlanEntryModel.meal_plan_id == plan_id,
            MealPlanEntryModel.meal_plan_id == MealPlanModel.id,
            MealPlanModel.user_id == user_id,
        )
        .values(recipe_id=None)
        .returning(MealPlanEntryModel.id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None
