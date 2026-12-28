from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.orm import Session

from app.db.models import GenerationJobModel, MealPlanEntryModel, MealPlanModel


@dataclass(frozen=True)
class NewMealPlanEntry:
    day: int
    meal: str
    title: str
    description: str
    calories_per_serving: int | None = None


def insert_queued_job(
    session: Session,
    *,
    job_id: UUID,
    user_id: UUID,
    input_payload: dict[str, Any],
) -> GenerationJobModel:
    """Insert a queued job using PostgreSQL's clock for created_at and flush."""
    stmt = (
        insert(GenerationJobModel)
        .values(
            id=job_id,
            user_id=user_id,
            status="queued",
            input=input_payload,
            meal_plan_id=None,
            error=None,
            created_at=func.now(),
            started_at=None,
            finished_at=None,
        )
        .returning(GenerationJobModel)
    )
    row = session.execute(stmt).scalar_one()
    return row


def delete_job_by_id(session: Session, *, job_id: UUID) -> bool:
    """Delete a job row by ID (used when enqueueing fails)."""
    stmt = (
        delete(GenerationJobModel)
        .where(GenerationJobModel.id == job_id)
        .returning(GenerationJobModel.id)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def expire_stale_jobs_for_user(
    session: Session,
    *,
    user_id: UUID,
    error_payload: dict[str, Any],
    queued_max_age: timedelta = timedelta(minutes=10),
    running_max_age: timedelta = timedelta(minutes=4),
) -> int:
    """Fail this user's stale queued/running jobs in one conditional update using DB time."""
    stmt = (
        update(GenerationJobModel)
        .where(
            GenerationJobModel.user_id == user_id,
            or_(
                (GenerationJobModel.status == "queued")
                & (GenerationJobModel.created_at < func.now() - queued_max_age),
                (GenerationJobModel.status == "running")
                & (
                    func.coalesce(GenerationJobModel.started_at, GenerationJobModel.created_at)
                    < func.now() - running_max_age
                ),
            ),
        )
        .values(
            status="failed",
            error=error_payload,
            finished_at=func.now(),
        )
    )
    result = session.execute(stmt)
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def get_job_by_id(
    session: Session,
    *,
    user_id: UUID,
    job_id: UUID,
) -> GenerationJobModel | None:
    """Fetch one job belonging to user_id."""
    stmt = select(GenerationJobModel).where(
        GenerationJobModel.id == job_id,
        GenerationJobModel.user_id == user_id,
    )
    return session.execute(stmt).scalar_one_or_none()


def get_active_job_for_user(
    session: Session,
    *,
    user_id: UUID,
) -> GenerationJobModel | None:
    """Fetch the user's queued or running job, if any."""
    stmt = select(GenerationJobModel).where(
        GenerationJobModel.user_id == user_id,
        GenerationJobModel.status.in_(("queued", "running")),
    )
    return session.execute(stmt).scalar_one_or_none()


def claim_queued_job(session: Session, *, job_id: UUID) -> GenerationJobModel | None:
    """Atomically move a queued job to running and return it, or None if already claimed."""
    stmt = (
        update(GenerationJobModel)
        .where(GenerationJobModel.id == job_id, GenerationJobModel.status == "queued")
        .values(status="running", started_at=func.now())
        .returning(GenerationJobModel)
    )
    return session.execute(stmt).scalar_one_or_none()


def complete_running_job_with_plan(
    session: Session,
    *,
    job_id: UUID,
    plan_id: UUID,
    user_id: UUID,
    title: str,
    dietary_preferences: Sequence[str],
    servings: int,
    entries: Sequence[NewMealPlanEntry],
) -> UUID | None:
    """In the current transaction, transition running->succeeded first, then save plan & meals."""
    claim_done = session.execute(
        update(GenerationJobModel)
        .where(GenerationJobModel.id == job_id, GenerationJobModel.status == "running")
        .values(status="succeeded", finished_at=func.now())
    )
    if int(claim_done.rowcount or 0) != 1:  # type: ignore[attr-defined]
        return None

    session.execute(
        insert(MealPlanModel).values(
            id=plan_id,
            user_id=user_id,
            title=title,
            dietary_preferences=list(dietary_preferences),
            servings=servings,
            created_at=func.now(),
        )
    )
    session.execute(
        insert(MealPlanEntryModel),
        [
            {
                "id": uuid4(),
                "meal_plan_id": plan_id,
                "day": entry.day,
                "meal": entry.meal,
                "title": entry.title,
                "description": entry.description,
                "calories_per_serving": entry.calories_per_serving,
                "recipe_id": None,
            }
            for entry in entries
        ],
    )
    session.execute(
        update(GenerationJobModel)
        .where(GenerationJobModel.id == job_id, GenerationJobModel.status == "succeeded")
        .values(meal_plan_id=plan_id)
    )
    return plan_id


def fail_running_job(
    session: Session,
    *,
    job_id: UUID,
    error_payload: dict[str, Any],
) -> bool:
    """Mark a still-running job as failed with a safe error payload."""
    stmt = (
        update(GenerationJobModel)
        .where(GenerationJobModel.id == job_id, GenerationJobModel.status == "running")
        .values(status="failed", error=error_payload, finished_at=func.now())
    )
    result = session.execute(stmt)
    return int(result.rowcount or 0) == 1  # type: ignore[attr-defined]
