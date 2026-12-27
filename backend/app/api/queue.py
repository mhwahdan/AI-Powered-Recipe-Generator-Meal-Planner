from typing import Protocol
from uuid import UUID

import redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

# Import directly from rq.queue rather than rq so rq.worker is never imported by the API.
from rq.queue import Queue
from rq.serializers import JSONSerializer

from app.api.settings import (
    DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
)
from app.domain.jobs import (
    MEAL_PLAN_JOB_FUNC,
    MEAL_PLAN_QUEUE_NAME,
    RQ_FAILURE_TTL_SECONDS,
    RQ_JOB_TIMEOUT_SECONDS,
    RQ_RESULT_TTL_SECONDS,
)


class JobQueueError(Exception):
    """Raised when a job ID cannot be enqueued in Redis."""


class JobQueue(Protocol):
    def enqueue(self, job_id: UUID) -> None: ...

    def close(self) -> None: ...


class RqJobQueue:
    """Enqueues only job IDs onto RQ using JSON serialization and bounded timeouts."""

    def __init__(
        self,
        redis_url: str,
        *,
        connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
        socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        self._client: redis.Redis = redis.Redis.from_url(
            redis_url,
            decode_responses=False,
            socket_connect_timeout=connect_timeout_seconds,
            socket_timeout=socket_timeout_seconds,
            retry=Retry(NoBackoff(), 0),
        )
        self._queue = Queue(
            MEAL_PLAN_QUEUE_NAME,
            connection=self._client,
            serializer=JSONSerializer,
        )

    def enqueue(self, job_id: UUID) -> None:
        job_id_str = str(job_id)
        try:
            self._queue.enqueue(
                MEAL_PLAN_JOB_FUNC,
                job_id_str,
                job_id=job_id_str,
                job_timeout=RQ_JOB_TIMEOUT_SECONDS,
                result_ttl=RQ_RESULT_TTL_SECONDS,
                failure_ttl=RQ_FAILURE_TTL_SECONDS,
                retry=None,
            )
        except (RedisError, OSError) as exc:
            raise JobQueueError(type(exc).__name__) from None

    def close(self) -> None:
        self._client.close()
