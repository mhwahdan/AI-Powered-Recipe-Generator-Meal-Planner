# 0003: Redis and RQ for background jobs

**Status:** Accepted, with the details in the step 3 spec

**Context.** Meal plan jobs need a queue, retries and a separate worker process.

**Decision.** Use RQ, added in step 3, with the Redis container that already holds sessions. PostgreSQL holds each job's status, input and result. Redis only carries the job ID to the worker.

**Why.** RQ is small, actively released and suits our synchronous code. Alternatives considered:

- **arq** is in maintenance-only mode.
- **Celery** has far more features and settings than one job type needs.
- **FastAPI background tasks** run inside the API process and are lost when it restarts.

**Consequences.** The worker is an extra container. The user sees job status from PostgreSQL, so it survives a Redis restart. The meal plan spec must say what happens to a job that is lost or stuck.
