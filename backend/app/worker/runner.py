import logging
from types import TracebackType
from typing import Any
from uuid import UUID

import redis
from rq.job import Job as RqJob
from rq.job_lifecycle import call_exception_handlers
from rq.queue import Queue
from rq.results import Result
from rq.serializers import JSONSerializer
from rq.timeouts import JobTimeoutException
from rq.worker import Worker

from app.db.session import DatabaseRuntime
from app.domain.jobs import MEAL_PLAN_QUEUE_NAME, mark_job_failed_safely
from app.shared.logging import configure_app_logging
from app.shared.schemas import SERVICE_UNAVAILABLE_MESSAGE, Error
from app.worker.settings import WorkerSettings, get_worker_settings

logger = logging.getLogger(__name__)

_TIMEOUT_ERROR = Error(
    code="ai_timeout",
    message="Generating the meal plan took too long. Please try again.",
    fields=[],
)
_UNAVAILABLE_ERROR = Error(
    code="service_unavailable",
    message=SERVICE_UNAVAILABLE_MESSAGE,
    fields=[],
)
_INTERNAL_ERROR = Error(
    code="internal_error",
    message="An unexpected error occurred while generating the meal plan.",
    fields=[],
)


def _extract_job_uuid(job: RqJob) -> UUID | None:
    raw: Any = job.args[0] if getattr(job, "args", None) else job.id
    try:
        return UUID(str(raw))
    except (ValueError, TypeError):
        return None


def _fail_db_job_from_worker(job: RqJob, error: Error) -> None:
    job_uuid = _extract_job_uuid(job)
    if job_uuid is None:
        return
    settings = get_worker_settings()
    db_runtime = DatabaseRuntime(settings.database)
    try:
        mark_job_failed_safely(db_runtime, job_id=job_uuid, error=error)
    finally:
        db_runtime.close()


def _handle_rq_exception(
    job: RqJob,
    exc_type: type[BaseException] | None,
    _exc_value: BaseException | None,
    _tb: TracebackType | None,
) -> bool:
    if exc_type is not None and issubclass(exc_type, JobTimeoutException):
        error = _TIMEOUT_ERROR
    elif exc_type is not None and issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        error = _UNAVAILABLE_ERROR
    else:
        error = _INTERNAL_ERROR
    _fail_db_job_from_worker(job, error)
    return False


def _handle_work_horse_killed(
    job: RqJob,
    _retpid: int,
    _ret_val: int,
    _rusage: Any,
) -> None:
    _fail_db_job_from_worker(job, _UNAVAILABLE_ERROR)


class MealPlanWorker(Worker):
    """RQ Worker that never logs/stores tracebacks and cleans up failed jobs immediately."""

    log_job_description = False
    log_result_lifespan = False

    def handle_exception(self, job: RqJob, *exc_info: Any) -> None:
        exc_type = exc_info[0] if exc_info else None
        exc_name = exc_type.__name__ if isinstance(exc_type, type) else "UnknownError"
        self.log.error("Worker %s: job %s failed (%s)", self.name, job.id, exc_name)
        call_exception_handlers(self._exc_handlers, job, *exc_info)

    def handle_job_failure(
        self,
        job: RqJob,
        queue: Queue,
        started_job_registry: Any = None,
        exc_string: str = "",
        execution: Any = None,
    ) -> None:
        _ = exc_string
        super().handle_job_failure(
            job=job,
            queue=queue,
            started_job_registry=started_job_registry,
            exc_string="",
            execution=execution,
        )
        try:
            Result.delete_all(job)
            job.delete(remove_from_queue=False)
        except Exception as cleanup_exc:
            logger.warning(
                "Could not clean up failed RQ job %s (%s)",
                job.id,
                type(cleanup_exc).__name__,
            )


def create_worker(
    redis_url: str,
    *,
    connection: redis.Redis | None = None,
) -> MealPlanWorker:
    """Create a configured MealPlanWorker using JSON serialization and safe failure handling."""
    conn: redis.Redis = (
        redis.Redis.from_url(
            redis_url,
            decode_responses=False,
            socket_connect_timeout=5.0,
            socket_timeout=None,
        )
        if connection is None
        else connection
    )
    queue = Queue(MEAL_PLAN_QUEUE_NAME, connection=conn, serializer=JSONSerializer)
    return MealPlanWorker(
        [queue],
        connection=conn,
        serializer=JSONSerializer,
        log_job_description=False,
        disable_default_exception_handler=True,
        exception_handlers=[_handle_rq_exception],
        work_horse_killed_handler=_handle_work_horse_killed,
    )


def run_worker(*, burst: bool = False, settings: WorkerSettings | None = None) -> None:
    """Configure app logging and run the RQ worker loop until stopped."""
    configure_app_logging()
    resolved = get_worker_settings() if settings is None else settings
    conn: redis.Redis = redis.Redis.from_url(
        resolved.redis_url,
        decode_responses=False,
        socket_connect_timeout=5.0,
        socket_timeout=None,
    )
    try:
        worker = create_worker(resolved.redis_url, connection=conn)
        worker.work(burst=burst, logging_level="WARNING")
    finally:
        conn.close()
