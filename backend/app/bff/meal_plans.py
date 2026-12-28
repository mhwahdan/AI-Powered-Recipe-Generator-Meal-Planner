import logging
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError

from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError
from app.shared.schemas import (
    ActiveJob,
    Calories,
    Job,
    MealPlan,
    MealPlanEntry,
    MealPlanPage,
    MealPlanSummary,
    MealType,
)

logger = logging.getLogger(__name__)


class MealPlansView(BaseModel):
    plans: MealPlanPage
    active_job: Job | None


class PlannedMeal(BaseModel):
    entry_id: UUID
    title: str
    description: str
    calories_per_serving: Calories
    recipe_id: UUID | None


class PlanDay(BaseModel):
    day: Annotated[int, Field(strict=True, ge=1, le=7)]
    breakfast: PlannedMeal
    lunch: PlannedMeal
    dinner: PlannedMeal
    calories_per_person: int | None


class MealPlanWeek(MealPlanSummary):
    days: Annotated[list[PlanDay], Field(min_length=7, max_length=7)]


def _upstream_invalid(message: str) -> AppError:
    logger.warning("%s", message)
    return AppError(
        status_code=503,
        code="service_unavailable",
        message=SERVICE_UNAVAILABLE_MESSAGE,
    )


def _to_planned_meal(entry: MealPlanEntry) -> PlannedMeal:
    return PlannedMeal(
        entry_id=entry.id,
        title=entry.title,
        description=entry.description,
        calories_per_serving=entry.calories_per_serving,
        recipe_id=entry.recipe_id,
    )


def _day_calories(*meals: MealPlanEntry) -> int | None:
    """Add up one serving of each meal; no total if any estimate is missing (CAL-04)."""
    known = [meal.calories_per_serving for meal in meals if meal.calories_per_serving is not None]
    return sum(known) if len(known) == len(meals) else None


def build_meal_plans_view(plans_data: Any, active_job_data: Any) -> MealPlansView:
    """Combine one page of meal plans with the user's active job (PLAN-18)."""
    try:
        plans = MealPlanPage.model_validate(plans_data)
    except ValidationError:
        raise _upstream_invalid("Core API GET /api/meal-plans returned invalid body") from None

    try:
        active = ActiveJob.model_validate(active_job_data)
    except ValidationError:
        raise _upstream_invalid("Core API GET /api/jobs/active returned invalid body") from None

    return MealPlansView(plans=plans, active_job=active.job)


def build_meal_plan_week(plan_data: Any) -> MealPlanWeek:
    """Arrange a core API meal plan into 7 ordered days with 3 meals each (PLAN-19)."""
    try:
        plan = MealPlan.model_validate(plan_data)
    except ValidationError:
        raise _upstream_invalid(
            "Core API GET /api/meal-plans/{plan_id} returned invalid body"
        ) from None

    by_slot: dict[tuple[int, MealType], MealPlanEntry] = {}
    for entry in plan.entries:
        slot = (entry.day, entry.meal)
        if slot in by_slot:
            raise _upstream_invalid("Core API meal plan contained duplicate day/meal slot")
        by_slot[slot] = entry

    days: list[PlanDay] = []
    for day_number in range(1, 8):
        breakfast = by_slot.get((day_number, MealType.BREAKFAST))
        lunch = by_slot.get((day_number, MealType.LUNCH))
        dinner = by_slot.get((day_number, MealType.DINNER))
        if breakfast is None or lunch is None or dinner is None:
            raise _upstream_invalid("Core API meal plan is missing a required day/meal slot")
        days.append(
            PlanDay(
                day=day_number,
                breakfast=_to_planned_meal(breakfast),
                lunch=_to_planned_meal(lunch),
                dinner=_to_planned_meal(dinner),
                calories_per_person=_day_calories(breakfast, lunch, dinner),
            )
        )

    return MealPlanWeek(
        id=plan.id,
        title=plan.title,
        dietary_preferences=plan.dietary_preferences,
        servings=plan.servings,
        created_at=plan.created_at,
        days=days,
    )
