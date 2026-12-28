import asyncio
import logging
from collections.abc import Callable
from datetime import UTC
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.interface import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    RecipeGenerator,
)
from app.db.jobs import (
    NewMealPlanEntry,
    claim_queued_job,
    complete_running_job_with_plan,
    delete_job_by_id,
    expire_stale_jobs_for_user,
    fail_running_job,
    get_active_job_for_user,
    get_job_by_id,
    insert_queued_job,
)
from app.db.models import GenerationJobModel
from app.db.session import DatabaseRuntime
from app.shared.schemas import (
    SERVICE_UNAVAILABLE_MESSAGE,
    ActiveJob,
    Error,
    GenerateMealPlanRequest,
    Job,
    JobStatus,
)

logger = logging.getLogger(__name__)

MEAL_PLAN_QUEUE_NAME = "meal_plans"
MEAL_PLAN_JOB_FUNC = "app.worker.jobs.run_meal_plan_job"
# Longer than Gemini's 120s plan timeout so normal slow runs and DB saves finish,
# and shorter than PLAN-07's 240s stale-running limit so RQ interrupts stuck jobs first.
RQ_JOB_TIMEOUT_SECONDS = 180
RQ_RESULT_TTL_SECONDS = 0
RQ_FAILURE_TTL_SECONDS = 0

ACTIVE_JOB_UNIQUE_INDEX = "uq_generation_jobs_active_user"

JOB_UNAVAILABLE_ERROR = Error(
    code="service_unavailable",
    message=SERVICE_UNAVAILABLE_MESSAGE,
    fields=[],
)
JOB_AI_INVALID_ERROR = Error(
    code="ai_invalid_response",
    message="The meal plan service returned an unusable answer. Please try again.",
    fields=[],
)
JOB_AI_UNAVAILABLE_ERROR = Error(
    code="ai_unavailable",
    message="The meal plan service is temporarily unavailable. Please try again.",
    fields=[],
)
JOB_TIMEOUT_ERROR = Error(
    code="ai_timeout",
    message="Generating the meal plan took too long. Please try again.",
    fields=[],
)
JOB_INTERNAL_ERROR = Error(
    code="internal_error",
    message="An unexpected error occurred while generating the meal plan.",
    fields=[],
)


class JobInProgressError(Exception):
    """Raised when the user already has a queued or running meal plan job."""


class JobNotFoundError(Exception):
    """Raised when a job does not exist or belongs to another user."""


class JobQueueUnavailableError(Exception):
    """Raised when the job could not be placed on the Redis queue."""


def _to_job(row: GenerationJobModel) -> Job:
    created_at = row.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    else:
        created_at = created_at.astimezone(UTC)

    error = Error.model_validate(row.error) if row.error is not None else None
    return Job(
        id=row.id,
        status=JobStatus(row.status),
        meal_plan_id=row.meal_plan_id,
        error=error,
        created_at=created_at,
    )


def _is_active_job_unique_violation(exc: IntegrityError) -> bool:
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None) == ACTIVE_JOB_UNIQUE_INDEX


def start_meal_plan_job(
    session: Session,
    *,
    user_id: UUID,
    request: GenerateMealPlanRequest,
    enqueue_job: Callable[[UUID], None],
    reserve_generation: Callable[[], bool] | None = None,
    release_generation: Callable[[], None] | None = None,
) -> Job:
    """Expire stale jobs, reserve limit, commit queued row, then enqueue only its ID."""
    expired = expire_stale_jobs_for_user(
        session,
        user_id=user_id,
        error_payload=JOB_UNAVAILABLE_ERROR.model_dump(mode="json"),
    )
    if expired > 0:
        session.commit()

    active = get_active_job_for_user(session, user_id=user_id)
    session.rollback()
    if active is not None:
        raise JobInProgressError("A meal plan is already being generated.")

    reserved = reserve_generation() if reserve_generation is not None else False

    job_id = uuid4()
    input_payload = request.model_dump(mode="json")
    try:
        row = insert_queued_job(
            session,
            job_id=job_id,
            user_id=user_id,
            input_payload=input_payload,
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if reserved and release_generation is not None:
            release_generation()
        if _is_active_job_unique_violation(exc):
            raise JobInProgressError("A meal plan is already being generated.") from None
        raise
    except Exception:
        session.rollback()
        if reserved and release_generation is not None:
            release_generation()
        raise

    job = _to_job(row)
    try:
        enqueue_job(job.id)
    except Exception as exc:
        logger.warning("Failed to enqueue meal plan job %s (%s)", job.id, type(exc).__name__)
        try:
            delete_job_by_id(session, job_id=job.id)
            session.commit()
        except Exception as cleanup_exc:
            session.rollback()
            logger.error(
                "Failed to delete unqueued job %s (%s)",
                job.id,
                type(cleanup_exc).__name__,
            )
        if reserved and release_generation is not None:
            release_generation()
        raise JobQueueUnavailableError("Could not enqueue meal plan job.") from None

    return job


def get_job(session: Session, *, user_id: UUID, job_id: UUID) -> Job:
    """Expire this user's stale jobs and return one job owned by user_id."""
    expired = expire_stale_jobs_for_user(
        session,
        user_id=user_id,
        error_payload=JOB_UNAVAILABLE_ERROR.model_dump(mode="json"),
    )
    if expired > 0:
        session.commit()
    row = get_job_by_id(session, user_id=user_id, job_id=job_id)
    if row is None:
        raise JobNotFoundError(str(job_id))
    return _to_job(row)


def get_active_job(session: Session, *, user_id: UUID) -> ActiveJob:
    """Expire this user's stale jobs and return their active job, if any."""
    expired = expire_stale_jobs_for_user(
        session,
        user_id=user_id,
        error_payload=JOB_UNAVAILABLE_ERROR.model_dump(mode="json"),
    )
    if expired > 0:
        session.commit()
    row = get_active_job_for_user(session, user_id=user_id)
    return ActiveJob(job=_to_job(row) if row is not None else None)


def mark_job_failed_safely(
    db_runtime: DatabaseRuntime,
    *,
    job_id: UUID,
    error: Error,
) -> None:
    """Best-effort transition of a running job to failed without leaking exception details."""
    try:
        with db_runtime.session_scope() as session:
            fail_running_job(
                session,
                job_id=job_id,
                error_payload=error.model_dump(mode="json"),
            )
            session.commit()
    except Exception as exc:
        logger.error("Could not mark job %s failed (%s)", job_id, type(exc).__name__)


def _classify_job_error(exc: BaseException) -> Error:
    if isinstance(exc, AiInvalidResponseError):
        return JOB_AI_INVALID_ERROR
    if isinstance(exc, AiUnavailableError):
        return JOB_AI_UNAVAILABLE_ERROR
    if isinstance(exc, AiTimeoutError):
        return JOB_TIMEOUT_ERROR
    # Detect RQ's JobTimeoutException by class name so domain code never imports rq.
    if type(exc).__name__ == "JobTimeoutException":
        return JOB_TIMEOUT_ERROR
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return JOB_UNAVAILABLE_ERROR
    if isinstance(exc, ValidationError):
        return JOB_AI_INVALID_ERROR
    return JOB_INTERNAL_ERROR


def execute_meal_plan_job(
    job_id: UUID,
    *,
    db_runtime: DatabaseRuntime,
    recipe_generator: RecipeGenerator,
) -> None:
    """Plain-Python meal plan job runner usable on Windows and without RQ (PLAN-04..06, GEN-07)."""
    with db_runtime.session_scope() as session:
        claimed = claim_queued_job(session, job_id=job_id)
        if claimed is None:
            session.commit()
            return
        user_id = claimed.user_id
        raw_input = dict(claimed.input)
        session.commit()

    # No database session or connection is held across the AI call (GEN-07).
    try:
        request = GenerateMealPlanRequest.model_validate(raw_input)
        generated = asyncio.run(recipe_generator.generate_meal_plan(request))
    except (KeyboardInterrupt, SystemExit) as exc:
        logger.warning("Meal plan job %s interrupted (%s)", job_id, type(exc).__name__)
        mark_job_failed_safely(db_runtime, job_id=job_id, error=_classify_job_error(exc))
        raise
    except BaseException as exc:
        logger.warning("Meal plan job %s failed (%s)", job_id, type(exc).__name__)
        mark_job_failed_safely(db_runtime, job_id=job_id, error=_classify_job_error(exc))
        return

    entries = [
        NewMealPlanEntry(
            day=meal.day,
            meal=meal.meal.value,
            title=meal.title,
            description=meal.description,
            calories_per_serving=meal.calories_per_serving,
        )
        for meal in generated.meals
    ]
    try:
        with db_runtime.session_scope() as session:
            saved_plan_id = complete_running_job_with_plan(
                session,
                job_id=job_id,
                plan_id=uuid4(),
                user_id=user_id,
                title=generated.title,
                dietary_preferences=[diet.value for diet in request.dietary_preferences],
                servings=request.servings,
                entries=entries,
            )
            session.commit()
            if saved_plan_id is None:
                logger.info("Meal plan job %s was no longer running; discarding plan.", job_id)
    except (KeyboardInterrupt, SystemExit) as exc:
        logger.warning("Meal plan job %s interrupted while saving (%s)", job_id, type(exc).__name__)
        mark_job_failed_safely(db_runtime, job_id=job_id, error=JOB_UNAVAILABLE_ERROR)
        raise
    except Exception as exc:
        logger.error("Failed to save meal plan for job %s (%s)", job_id, type(exc).__name__)
        mark_job_failed_safely(db_runtime, job_id=job_id, error=JOB_UNAVAILABLE_ERROR)
