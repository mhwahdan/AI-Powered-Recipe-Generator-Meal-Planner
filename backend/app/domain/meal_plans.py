import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.ai.interface import MealRecipeRequest, RecipeGenerator
from app.db.meal_plans import (
    MealPlanEntryContext,
    delete_meal_plan_by_id,
    get_meal_plan_by_id,
    get_meal_plan_entry_for_user,
    link_recipe_to_entry_if_empty,
    list_meal_plans_page,
    unlink_meal_plan_entry_recipe,
)
from app.db.models import MealPlanModel
from app.db.recipes import get_recipe_by_id, insert_recipe
from app.db.session import DatabaseRuntime
from app.domain.recipes import ensure_utc, recipe_row_to_schema
from app.shared.schemas import (
    Diet,
    MealPlan,
    MealPlanEntry,
    MealPlanPage,
    MealPlanSummary,
    MealType,
    Recipe,
    RecipeContent,
)

_MAX_LINK_RACE_ATTEMPTS = 5


class MealPlanNotFoundError(Exception):
    """Raised when a meal plan does not exist or belongs to another user."""


class MealPlanEntryNotFoundError(Exception):
    """Raised when a meal plan entry does not exist for the given user and plan."""


def _to_summary(row: MealPlanModel) -> MealPlanSummary:
    return MealPlanSummary(
        id=row.id,
        title=row.title,
        dietary_preferences=[Diet(diet) for diet in row.dietary_preferences],
        servings=row.servings,
        created_at=ensure_utc(row.created_at),
    )


def _to_meal_plan(row: MealPlanModel) -> MealPlan:
    return MealPlan(
        id=row.id,
        title=row.title,
        dietary_preferences=[Diet(diet) for diet in row.dietary_preferences],
        servings=row.servings,
        created_at=ensure_utc(row.created_at),
        entries=[
            MealPlanEntry(
                id=entry.id,
                day=entry.day,
                meal=MealType(entry.meal),
                title=entry.title,
                description=entry.description,
                calories_per_serving=entry.calories_per_serving,
                recipe_id=entry.recipe_id,
            )
            for entry in row.entries
        ],
    )


def list_meal_plans(
    session: Session,
    *,
    user_id: UUID,
    page: int,
    page_size: int,
) -> MealPlanPage:
    """Return one page of the signed-in user's meal plans newest first, without entries."""
    rows, total = list_meal_plans_page(session, user_id=user_id, page=page, page_size=page_size)
    return MealPlanPage(
        items=[_to_summary(row) for row in rows],
        page=page,
        page_size=page_size,
        total=total,
    )


def get_meal_plan(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
) -> MealPlan:
    """Return one meal plan owned by user_id with its 21 meals ordered by day and meal."""
    row = get_meal_plan_by_id(session, user_id=user_id, plan_id=plan_id)
    if row is None:
        raise MealPlanNotFoundError(str(plan_id))
    return _to_meal_plan(row)


def delete_meal_plan(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
) -> None:
    """Delete one meal plan owned by user_id in a single statement."""
    deleted = delete_meal_plan_by_id(session, user_id=user_id, plan_id=plan_id)
    session.commit()
    if not deleted:
        raise MealPlanNotFoundError(str(plan_id))


def unlink_entry_recipe(
    session: Session,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
) -> None:
    """Remove any recipe link from an entry belonging to user_id and plan_id."""
    updated = unlink_meal_plan_entry_recipe(
        session,
        user_id=user_id,
        plan_id=plan_id,
        entry_id=entry_id,
    )
    session.commit()
    if not updated:
        raise MealPlanEntryNotFoundError(str(entry_id))


def _read_entry_or_existing_recipe(
    db_runtime: DatabaseRuntime,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
) -> tuple[MealPlanEntryContext, Recipe | None]:
    with db_runtime.session_scope() as session:
        last_ctx: MealPlanEntryContext | None = None
        for _ in range(_MAX_LINK_RACE_ATTEMPTS):
            ctx = get_meal_plan_entry_for_user(
                session,
                user_id=user_id,
                plan_id=plan_id,
                entry_id=entry_id,
            )
            if ctx is None:
                raise MealPlanEntryNotFoundError(str(entry_id))
            last_ctx = ctx
            if ctx.recipe_id is None:
                return ctx, None
            existing = get_recipe_by_id(session, user_id=user_id, recipe_id=ctx.recipe_id)
            if existing is not None:
                return ctx, recipe_row_to_schema(existing)
            session.rollback()
        assert last_ctx is not None
        return last_ctx, None


def _save_and_link_or_fetch_winner(
    db_runtime: DatabaseRuntime,
    *,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
    content: RecipeContent,
    clock: Callable[[], datetime],
) -> Recipe:
    with db_runtime.session_scope() as session:
        for _ in range(_MAX_LINK_RACE_ATTEMPTS):
            row = insert_recipe(
                session,
                recipe_id=uuid4(),
                user_id=user_id,
                content=content,
                created_at=clock().astimezone(UTC),
            )
            linked = link_recipe_to_entry_if_empty(
                session,
                user_id=user_id,
                plan_id=plan_id,
                entry_id=entry_id,
                recipe_id=row.id,
            )
            if linked:
                session.commit()
                return recipe_row_to_schema(row)

            session.rollback()
            current = get_meal_plan_entry_for_user(
                session,
                user_id=user_id,
                plan_id=plan_id,
                entry_id=entry_id,
            )
            if current is None:
                raise MealPlanEntryNotFoundError(str(entry_id))
            if current.recipe_id is None:
                continue
            winner = get_recipe_by_id(session, user_id=user_id, recipe_id=current.recipe_id)
            if winner is not None:
                return recipe_row_to_schema(winner)
            session.rollback()
        raise RuntimeError("Could not link meal plan entry recipe due to concurrent updates.")


async def create_or_get_entry_recipe(
    *,
    db_runtime: DatabaseRuntime,
    recipe_generator: RecipeGenerator,
    user_id: UUID,
    plan_id: UUID,
    entry_id: UUID,
    now: Callable[[], datetime] | None = None,
    before_generate: Callable[[], Awaitable[None]] | None = None,
    add_photo: Callable[[RecipeContent], Awaitable[RecipeContent]] | None = None,
) -> Recipe:
    """Return an entry's existing recipe or generate, save, and atomically link one (GEN-07)."""
    clock = now if now is not None else lambda: datetime.now(UTC)

    ctx, existing = await asyncio.to_thread(
        _read_entry_or_existing_recipe,
        db_runtime,
        user_id=user_id,
        plan_id=plan_id,
        entry_id=entry_id,
    )
    if existing is not None:
        return existing

    if before_generate is not None:
        await before_generate()

    # No database session, transaction, or connection is held across the AI call (GEN-07).
    ai_request = MealRecipeRequest(
        title=ctx.title,
        description=ctx.description,
        dietary_preferences=[Diet(diet) for diet in ctx.dietary_preferences],
        servings=ctx.servings,
        count=1,
        calories_per_serving=ctx.calories_per_serving,
    )
    generated = (await recipe_generator.generate_recipes(ai_request))[0]
    if add_photo is not None:
        generated = await add_photo(generated)

    return await asyncio.to_thread(
        _save_and_link_or_fetch_winner,
        db_runtime,
        user_id=user_id,
        plan_id=plan_id,
        entry_id=entry_id,
        content=generated,
        clock=clock,
    )
