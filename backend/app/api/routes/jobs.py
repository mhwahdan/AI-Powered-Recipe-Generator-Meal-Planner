from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.auth import get_current_user
from app.api.queue import JobQueue
from app.db.session import DatabaseRuntime
from app.domain import (
    JobInProgressError,
    JobNotFoundError,
    JobQueueUnavailableError,
    start_meal_plan_job,
)
from app.domain import get_active_job as get_user_active_job
from app.domain import get_job as get_user_job
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError, Error
from app.shared.schemas import ActiveJob, GenerateMealPlanRequest, Job, User

router = APIRouter(tags=["meal-plans"])


def _get_db_session(request: Request) -> Iterator[Session]:
    runtime = request.app.state.db_runtime
    assert isinstance(runtime, DatabaseRuntime)
    with runtime.session_scope() as session:
        yield session


def _get_job_queue(request: Request) -> JobQueue:
    queue: JobQueue = request.app.state.job_queue
    return queue


@router.post(
    "/api/meal-plans/generate",
    operation_id="generateMealPlan",
    summary="Start generating a weekly plan",
    status_code=202,
    response_model=Job,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        409: {
            "model": Error,
            "description": "The user already has a plan being generated (`job_in_progress`)",
        },
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
        503: {"model": Error, "description": "Queue is unavailable (`service_unavailable`)"},
    },
)
def generate_meal_plan(
    payload: GenerateMealPlanRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
    job_queue: Annotated[JobQueue, Depends(_get_job_queue)],
) -> Job:
    try:
        return start_meal_plan_job(
            session,
            user_id=current_user.id,
            request=payload,
            enqueue_job=job_queue.enqueue,
        )
    except JobInProgressError:
        raise AppError(
            status_code=409,
            code="job_in_progress",
            message="A meal plan is already being generated. Please wait for it to finish.",
        ) from None
    except JobQueueUnavailableError:
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message=SERVICE_UNAVAILABLE_MESSAGE,
        ) from None


@router.get(
    "/api/jobs/active",
    operation_id="getActiveJob",
    summary="Get the job in progress, if any",
    response_model=ActiveJob,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
    },
)
def get_active_job(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
) -> ActiveJob:
    return get_user_active_job(session, user_id=current_user.id)


@router.get(
    "/api/jobs/{job_id}",
    operation_id="getJob",
    summary="Check a generation job",
    response_model=Job,
    responses={
        401: {"model": Error, "description": "No valid access token (`not_authenticated`)"},
        404: {"model": Error, "description": "Missing, or belongs to someone else (`not_found`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def get_job(
    job_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(_get_db_session)],
) -> Job:
    try:
        return get_user_job(session, user_id=current_user.id, job_id=job_id)
    except JobNotFoundError:
        raise AppError(status_code=404, code="not_found", message="Job not found.") from None
