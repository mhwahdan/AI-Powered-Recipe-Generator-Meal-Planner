import ast
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jwt
import pytest
import redis
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from google.genai import types
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL

from app.ai.gemini import GeminiRecipeGenerator
from app.ai.interface import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    GeneratedMealPlan,
)
from app.ai.sample import SampleRecipeGenerator
from app.api.main import create_app
from app.api.queue import JobQueueError, RqJobQueue
from app.api.settings import ApiSettings
from app.bff.sessions import SessionData, SessionStore
from app.db.session import DatabaseRuntime, create_db_engine
from app.db.settings import DatabaseSettings
from app.domain.jobs import (
    MEAL_PLAN_QUEUE_NAME,
    RQ_FAILURE_TTL_SECONDS,
    RQ_JOB_TIMEOUT_SECONDS,
    RQ_RESULT_TTL_SECONDS,
    execute_meal_plan_job,
)
from app.shared.schemas import GenerateMealPlanRequest, MealType, User
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


class _TestKey:
    def __init__(self, kid: str = "plan-job-key") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(
        self, user_id: uuid.UUID, email: str = "planner@example.com"
    ) -> dict[str, str]:
        token = jwt.encode(
            valid_claims(sub=str(user_id), email=email),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        return {"Authorization": f"Bearer {token}"}


class _RecordingQueue:
    def __init__(
        self,
        *,
        on_enqueue: Any | None = None,
        error: Exception | None = None,
    ) -> None:
        self.enqueued: list[uuid.UUID] = []
        self._on_enqueue = on_enqueue
        self._error = error

    def enqueue(self, job_id: uuid.UUID) -> None:
        self.enqueued.append(job_id)
        if self._on_enqueue is not None:
            self._on_enqueue(job_id)
        if self._error is not None:
            raise self._error

    def close(self) -> None:
        return


class _FakePlanGenerator:
    def __init__(
        self,
        *,
        plan: GeneratedMealPlan | None = None,
        error: BaseException | None = None,
        on_call: Any | None = None,
    ) -> None:
        self.calls: list[GenerateMealPlanRequest] = []
        self._plan = plan
        self._error = error
        self._on_call = on_call

    async def generate_recipes(self, request: Any, inspiration: Any = ()) -> Any:
        _ = inspiration
        raise NotImplementedError

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        self.calls.append(request)
        if self._on_call is not None:
            self._on_call(request)
        if self._error is not None:
            raise self._error
        if self._plan is not None:
            return self._plan
        return await SampleRecipeGenerator(plan_delay_seconds=0.0).generate_meal_plan(request)


def _make_settings(
    auth_url: str,
    database_url: URL,
    *,
    redis_url: str = "redis://127.0.0.1:56379/0",
    redis_socket_timeout_seconds: float = 1.0,
) -> ApiSettings:
    return ApiSettings(
        database=DatabaseSettings(url=database_url),
        auth_url=auth_url,
        redis_url=redis_url,
        redis_connect_timeout_seconds=redis_socket_timeout_seconds,
        redis_socket_timeout_seconds=redis_socket_timeout_seconds,
    )


def _assert_error(response: Any, *, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code
    body = response.json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"].strip() != ""
    assert isinstance(body["fields"], list)
    return body


def _make_db_runtime(database_url: URL, engine: Engine) -> DatabaseRuntime:
    return DatabaseRuntime(DatabaseSettings(url=database_url), engine=engine)


@contextmanager
def _hanging_tcp_server() -> Iterator[int]:
    """Accept TCP connections and never send any bytes back."""
    stop_event = threading.Event()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.2)
    port = int(server.getsockname()[1])
    accepted: list[socket.socket] = []

    def _accept_loop() -> None:
        while not stop_event.is_set():
            try:
                conn, _addr = server.accept()
                accepted.append(conn)
            except TimeoutError:
                continue
            except OSError:
                break

    thread = threading.Thread(target=_accept_loop, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        stop_event.set()
        for conn in accepted:
            with suppress(OSError):
                conn.close()
        server.close()
        thread.join(timeout=2.0)


@contextmanager
def _clean_redis(redis_url: str) -> Iterator[redis.Redis]:
    client: redis.Redis = redis.Redis.from_url(redis_url, decode_responses=False)
    try:
        client.flushdb()
        yield client
    finally:
        client.flushdb()
        client.close()


def _scan_all_rq_values(client: redis.Redis) -> dict[str, str]:
    """Read every rq:* key in Redis and decode its content safely for leakage assertions."""
    dump: dict[str, str] = {}
    for raw_key in client.scan_iter(match="rq:*"):
        key = raw_key.decode("utf-8", errors="replace") if isinstance(raw_key, bytes) else raw_key
        key_type = client.type(raw_key)
        t = key_type.decode("utf-8") if isinstance(key_type, bytes) else str(key_type)
        if t == "string":
            val = client.get(raw_key)
            dump[key] = repr(val)
        elif t == "hash":
            hval = client.hgetall(raw_key)
            dump[key] = repr(hval)
        elif t == "list":
            dump[key] = repr(client.lrange(raw_key, 0, -1))
        elif t == "set":
            dump[key] = repr(client.smembers(raw_key))
        elif t == "zset":
            dump[key] = repr(client.zrange(raw_key, 0, -1, withscores=True))
        elif t == "stream":
            dump[key] = repr(client.xrange(raw_key, "-", "+"))
        else:
            dump[key] = f"<{t}>"
    return dump


def test_ac_plan_01_start_run_and_complete_job_in_sample_mode(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-01, PLAN-01, PLAN-05, PLAN-08, PLAN-12: start -> run -> 21 meals saved."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            assert client.get("/api/jobs/active", headers=headers).json() == {"job": None}

            resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["tomato", "lentils"], "dietary_preferences": ["vegan"]},
            )
            assert resp.status_code == 202
            job = resp.json()
            job_id = uuid.UUID(job["id"])
            assert job["status"] == "queued"
            assert job["meal_plan_id"] is None
            assert job["error"] is None
            created_at = datetime.fromisoformat(job["created_at"])
            assert created_at.tzinfo is not None
            assert created_at.utcoffset() == timedelta(0)
            assert queue.enqueued == [job_id]

            active = client.get("/api/jobs/active", headers=headers)
            assert active.status_code == 200
            assert active.json() == {"job": job}

            execute_meal_plan_job(
                job_id,
                db_runtime=_make_db_runtime(test_database_url, db_engine),
                recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
            )

            done_resp = client.get(f"/api/jobs/{job_id}", headers=headers)
            assert done_resp.status_code == 200
            done = done_resp.json()
            assert done["status"] == "succeeded"
            assert done["error"] is None
            assert done["meal_plan_id"] is not None
            plan_id = uuid.UUID(done["meal_plan_id"])

            assert client.get("/api/jobs/active", headers=headers).json() == {"job": None}

    with db_engine.connect() as conn:
        plan_row = conn.execute(
            text(
                "SELECT user_id, title, dietary_preferences, servings "
                "FROM app.meal_plans WHERE id = :id"
            ),
            {"id": plan_id},
        ).one()
        assert plan_row[0] == user_id
        assert plan_row[1].strip()
        assert plan_row[2] == ["vegan"]
        assert plan_row[3] == 2

        entries = conn.execute(
            text(
                "SELECT day, meal, recipe_id FROM app.meal_plan_entries "
                "WHERE meal_plan_id = :id ORDER BY day, meal"
            ),
            {"id": plan_id},
        ).all()
        assert len(entries) == 21
        expected_slots = {(d, m.value) for d in range(1, 8) for m in MealType}
        assert {(row[0], row[1]) for row in entries} == expected_slots
        assert all(row[2] is None for row in entries)


def test_job_committed_before_enqueue_and_only_job_id_is_queued(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-01: job row is committed before enqueueing; queue receives only the job UUID."""
    key = _TestKey()
    user_id = uuid.uuid4()
    seen_on_separate_conn: list[str] = []

    def _check_committed(job_id: uuid.UUID) -> None:
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            with other_engine.connect() as conn:
                status = conn.execute(
                    text("SELECT status FROM app.generation_jobs WHERE id = :id"),
                    {"id": job_id},
                ).scalar_one()
                seen_on_separate_conn.append(str(status))
        finally:
            other_engine.dispose()

    queue = _RecordingQueue(on_enqueue=_check_committed)
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(user_id),
                json={"ingredients": ["pasta"]},
            )
    assert resp.status_code == 202
    assert seen_on_separate_conn == ["queued"]
    assert queue.enqueued == [uuid.UUID(resp.json()["id"])]


def test_generate_meal_plan_validation_and_auth(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-01, GEN-03, GEN-04: auth and validation rules match the contract."""
    key = _TestKey()
    queue = _RecordingQueue()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers = key.bearer_header(uuid.uuid4())
        with TestClient(app) as client:
            _assert_error(
                client.post("/api/meal-plans/generate", json={"ingredients": ["rice"]}),
                status_code=401,
                code="not_authenticated",
            )
            _assert_error(
                client.get("/api/jobs/active"),
                status_code=401,
                code="not_authenticated",
            )
            _assert_error(
                client.get(f"/api/jobs/{uuid.uuid4()}"),
                status_code=401,
                code="not_authenticated",
            )

            cases = [
                ({}, "ingredients"),
                ({"ingredients": ["   "]}, "ingredients.0"),
                ({"ingredients": [f"i{n}" for n in range(31)]}, "ingredients"),
                ({"dietary_preferences": ["unknown_diet"]}, "dietary_preferences.0"),
                ({"ingredients": ["rice"], "servings": 0}, "servings"),
                ({"ingredients": ["rice"], "servings": 13}, "servings"),
                ({"ingredients": ["bad\x00item"]}, "ingredients.0"),
            ]
            for payload, expected_field in cases:
                body = _assert_error(
                    client.post("/api/meal-plans/generate", headers=headers, json=payload),
                    status_code=422,
                    code="validation_error",
                )
                assert expected_field in {f["field"] for f in body["fields"]}

            bad_uuid = _assert_error(
                client.get("/api/jobs/not-a-uuid", headers=headers),
                status_code=422,
                code="validation_error",
            )
            assert "job_id" in {f["field"] for f in bad_uuid["fields"]}

    assert queue.enqueued == []


def test_ac_plan_02_concurrent_requests_and_retry_after_finish(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-02, PLAN-02: two simultaneous requests -> one 202 and one 409, never 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    queue = _RecordingQueue()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers = key.bearer_header(user_id)
        barrier = threading.Barrier(2)

        def _post() -> tuple[int, dict[str, Any]]:
            with TestClient(app) as client:
                barrier.wait(timeout=5.0)
                resp = client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": ["tomato"]},
                )
                return resp.status_code, resp.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _post(), range(2)))

        statuses = sorted(code for code, _body in results)
        assert statuses == [202, 409]
        accepted = next(body for code, body in results if code == 202)
        conflict = next(body for code, body in results if code == 409)
        assert conflict["code"] == "job_in_progress"

        # Another user can start concurrently.
        with TestClient(app) as client:
            other_resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(other_user_id),
                json={"ingredients": ["rice"]},
            )
            assert other_resp.status_code == 202

            # After the first user's job ends, they can start another.
            execute_meal_plan_job(
                uuid.UUID(accepted["id"]),
                db_runtime=_make_db_runtime(test_database_url, db_engine),
                recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
            )
            second_resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["pasta"]},
            )
            assert second_resp.status_code == 202
            assert second_resp.json()["id"] != accepted["id"]


def test_ac_plan_03_redis_unreachable_and_hanging_clean_up_and_api_still_serves(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-03, PLAN-03: unreachable or hanging Redis -> 503 fast, no leftover job row."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)
    closed_port = get_closed_local_port()

    with fake_jwks_server([key.public_jwk()]) as jwks, _hanging_tcp_server() as hang_port:
        # 1) Unreachable Redis (connection refused)
        app_down = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=f"redis://127.0.0.1:{closed_port}/0",
                redis_socket_timeout_seconds=1.0,
            ),
            db_engine=db_engine,
        )
        with TestClient(app_down) as client:
            # Non-queue endpoints work normally while Redis is down.
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/config").status_code == 200
            assert client.get("/api/me", headers=headers).status_code == 200
            assert client.get("/api/recipes", headers=headers).status_code == 200
            assert client.get("/api/jobs/active", headers=headers).json() == {"job": None}

            start = time.monotonic()
            resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["tomato"]},
            )
            elapsed = time.monotonic() - start
            _assert_error(resp, status_code=503, code="service_unavailable")
            assert elapsed < 4.0

        # 2) Hanging Redis (accepts connection, never answers)
        app_hang = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=f"redis://127.0.0.1:{hang_port}/0",
                redis_socket_timeout_seconds=0.5,
            ),
            db_engine=db_engine,
        )
        with TestClient(app_hang) as client:
            start = time.monotonic()
            resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["tomato"]},
            )
            elapsed = time.monotonic() - start
            _assert_error(resp, status_code=503, code="service_unavailable")
            assert elapsed < 4.0

    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.generation_jobs")).scalar_one() == 0

    # If a job ID somehow reached the worker after the row was deleted, stop quietly.
    gen = _FakePlanGenerator()
    execute_meal_plan_job(
        uuid.uuid4(),
        db_runtime=_make_db_runtime(test_database_url, db_engine),
        recipe_generator=gen,
    )
    assert gen.calls == []
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plans")).scalar_one() == 0


def test_ac_plan_04_duplicate_job_delivery_saves_one_plan(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-04, PLAN-04: delivering the same job twice runs AI once and saves one plan."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(user_id),
                json={"ingredients": ["lentils"]},
            )
            assert resp.status_code == 202
            job_id = uuid.UUID(resp.json()["id"])

    runtime = _make_db_runtime(test_database_url, db_engine)
    gen = _FakePlanGenerator()
    barrier = threading.Barrier(2)

    def _run() -> None:
        barrier.wait(timeout=5.0)
        execute_meal_plan_job(job_id, db_runtime=runtime, recipe_generator=gen)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: _run(), range(2)))

    # Third sequential delivery also does nothing.
    execute_meal_plan_job(job_id, db_runtime=runtime, recipe_generator=gen)

    assert len(gen.calls) == 1
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plans")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plan_entries")).scalar_one() == 21


@pytest.mark.parametrize(
    ("ai_error", "expected_code"),
    [
        (AiInvalidResponseError("unusable"), "ai_invalid_response"),
        (AiUnavailableError("down"), "ai_unavailable"),
        (AiTimeoutError("slow"), "ai_timeout"),
    ],
)
def test_ac_plan_05_ai_failures_mark_job_failed_without_saving_plan(
    db_engine: Engine,
    test_database_url: URL,
    ai_error: Exception,
    expected_code: str,
) -> None:
    """AC-PLAN-05, PLAN-06, PLAN-10, PLAN-11: AI errors fail the job safely and save nothing."""
    key = _TestKey()
    user_id = uuid.uuid4()
    headers = key.bearer_header(user_id)
    queue = _RecordingQueue()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"dietary_preferences": ["vegan"]},
            )
            job_id = uuid.UUID(resp.json()["id"])

            execute_meal_plan_job(
                job_id,
                db_runtime=_make_db_runtime(test_database_url, db_engine),
                recipe_generator=_FakePlanGenerator(error=ai_error),
            )

            job = client.get(f"/api/jobs/{job_id}", headers=headers).json()
            assert job["status"] == "failed"
            assert job["meal_plan_id"] is None
            assert job["error"]["code"] == expected_code
            assert job["error"]["fields"] == []
            assert client.get("/api/jobs/active", headers=headers).json() == {"job": None}

    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plans")).scalar_one() == 0


def test_no_db_transaction_or_connection_held_during_ai_call(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """GEN-07, PLAN-11: zero checked-out connections and zero idle-in-transaction during AI call."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(user_id),
                json={"ingredients": ["tomato"]},
            )
            job_id = uuid.UUID(resp.json()["id"])

    observed: dict[str, int] = {}

    def _inspect_db(_req: GenerateMealPlanRequest) -> None:
        observed["checkedout"] = db_engine.pool.checkedout()  # type: ignore[attr-defined]
        probe_engine = create_db_engine(database_url=test_database_url)
        try:
            with probe_engine.connect() as conn:
                idle_tx = conn.execute(
                    text(
                        """
                        SELECT COUNT(*) FROM pg_stat_activity
                        WHERE datname = current_database()
                          AND state = 'idle in transaction'
                        """
                    )
                ).scalar_one()
                observed["idle_in_tx"] = int(idle_tx)
        finally:
            probe_engine.dispose()

    execute_meal_plan_job(
        job_id,
        db_runtime=_make_db_runtime(test_database_url, db_engine),
        recipe_generator=_FakePlanGenerator(on_call=_inspect_db),
    )
    assert observed == {"checkedout": 0, "idle_in_tx": 0}


def test_ac_plan_06_stale_job_boundaries_and_late_worker_saves_nothing(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-06, PLAN-05, PLAN-07: queued >10m and running >4m expire; late worker discards."""
    key = _TestKey()
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    queue = _RecordingQueue()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers_a = key.bearer_header(user_a)
        headers_b = key.bearer_header(user_b)
        with TestClient(app) as client:
            # 1) Queued for 9m50s stays queued; 10m10s fails in getJob / getActiveJob / start.
            j_q = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers_a,
                    json={"ingredients": ["tomato"]},
                ).json()["id"]
            )
            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE app.generation_jobs "
                        "SET created_at = NOW() - INTERVAL '9 minutes 50 seconds' "
                        "WHERE id = :id"
                    ),
                    {"id": j_q},
                )
            assert client.get(f"/api/jobs/{j_q}", headers=headers_a).json()["status"] == "queued"
            assert client.get("/api/jobs/active", headers=headers_a).json()["job"]["id"] == str(j_q)

            # Another user's stale job must NOT be touched when user_b reads their active job.
            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE app.generation_jobs "
                        "SET created_at = NOW() - INTERVAL '10 minutes 10 seconds' "
                        "WHERE id = :id"
                    ),
                    {"id": j_q},
                )
            assert client.get("/api/jobs/active", headers=headers_b).json() == {"job": None}
            with db_engine.connect() as conn:
                assert (
                    conn.execute(
                        text("SELECT status FROM app.generation_jobs WHERE id = :id"),
                        {"id": j_q},
                    ).scalar_one()
                    == "queued"
                )

            expired_q = client.get(f"/api/jobs/{j_q}", headers=headers_a).json()
            assert expired_q["status"] == "failed"
            assert expired_q["error"]["code"] == "service_unavailable"

            # 2) Running for 3m50s stays running; 4m10s fails and allows a new job.
            j_r = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers_a,
                    json={"ingredients": ["lentils"]},
                ).json()["id"]
            )
            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE app.generation_jobs "
                        "SET status = 'running', "
                        "started_at = NOW() - INTERVAL '3 minutes 50 seconds' "
                        "WHERE id = :id"
                    ),
                    {"id": j_r},
                )
            assert client.get(f"/api/jobs/{j_r}", headers=headers_a).json()["status"] == "running"

            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE app.generation_jobs "
                        "SET started_at = NOW() - INTERVAL '4 minutes 10 seconds' "
                        "WHERE id = :id"
                    ),
                    {"id": j_r},
                )
            # Expire via getActiveJob
            assert client.get("/api/jobs/active", headers=headers_a).json() == {"job": None}
            expired_r = client.get(f"/api/jobs/{j_r}", headers=headers_a).json()
            assert expired_r["status"] == "failed"
            assert expired_r["error"]["code"] == "service_unavailable"

            # 3) Expire via generateMealPlan itself, and verify late worker saves NOTHING.
            j_late = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers_a,
                    json={"ingredients": ["rice"]},
                ).json()["id"]
            )

            def _expire_mid_flight(_req: GenerateMealPlanRequest) -> None:
                # Simulate user calling generateMealPlan after 4m10s while AI is still running.
                with db_engine.begin() as conn:
                    conn.execute(
                        text(
                            "UPDATE app.generation_jobs "
                            "SET started_at = NOW() - INTERVAL '4 minutes 10 seconds' "
                            "WHERE id = :id"
                        ),
                        {"id": j_late},
                    )
                new_resp = client.post(
                    "/api/meal-plans/generate",
                    headers=headers_a,
                    json={"ingredients": ["beans"]},
                )
                assert new_resp.status_code == 202

            execute_meal_plan_job(
                j_late,
                db_runtime=_make_db_runtime(test_database_url, db_engine),
                recipe_generator=_FakePlanGenerator(on_call=_expire_mid_flight),
            )
            late_after = client.get(f"/api/jobs/{j_late}", headers=headers_a).json()
            assert late_after["status"] == "failed"
            assert late_after["meal_plan_id"] is None

    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plans")).scalar_one() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plan_entries")).scalar_one() == 0


def test_other_users_job_returns_identical_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-07, GEN-02, PLAN-08: another user's job returns the exact same 404 as missing."""
    key = _TestKey()
    owner = uuid.uuid4()
    other = uuid.uuid4()
    missing = uuid.uuid4()
    queue = _RecordingQueue()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with TestClient(app) as client:
            job_id = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(owner),
                json={"ingredients": ["tomato"]},
            ).json()["id"]

            other_headers = key.bearer_header(other)
            r_other = client.get(f"/api/jobs/{job_id}", headers=other_headers)
            r_missing = client.get(f"/api/jobs/{missing}", headers=other_headers)
            _assert_error(r_other, status_code=404, code="not_found")
            assert r_other.json() == r_missing.json()
            assert client.get("/api/jobs/active", headers=other_headers).json() == {"job": None}


def test_unexpected_timeout_and_db_save_failures_hide_exception_text(
    db_engine: Engine,
    test_database_url: URL,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PLAN-06: unexpected errors, JobTimeoutException, and DB save errors hide exception text."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    runtime = _make_db_runtime(test_database_url, db_engine)

    class JobTimeoutException(BaseException):
        pass

    secret = "ULTRA-SECRET-USER-TEXT-999"

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client, caplog.at_level(logging.INFO, logger="app"):
            # 1) Unexpected RuntimeError
            j1 = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": [secret]},
                ).json()["id"]
            )
            execute_meal_plan_job(
                j1,
                db_runtime=runtime,
                recipe_generator=_FakePlanGenerator(error=RuntimeError(f"boom {secret}")),
            )
            b1 = client.get(f"/api/jobs/{j1}", headers=headers).json()
            assert b1["status"] == "failed"
            assert b1["error"]["code"] == "internal_error"
            assert secret not in json.dumps(b1)

            # 2) Simulated RQ JobTimeoutException
            j2 = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": [secret]},
                ).json()["id"]
            )
            execute_meal_plan_job(
                j2,
                db_runtime=runtime,
                recipe_generator=_FakePlanGenerator(error=JobTimeoutException(f"timeout {secret}")),
            )
            b2 = client.get(f"/api/jobs/{j2}", headers=headers).json()
            assert b2["status"] == "failed"
            assert b2["error"]["code"] == "ai_timeout"
            assert secret not in json.dumps(b2)

            # 3) DB error while saving meal_plan_entries rolls back plan and marks job failed.
            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        CREATE OR REPLACE FUNCTION app.fail_entry_probe()
                        RETURNS trigger AS $$
                        BEGIN
                            RAISE EXCEPTION 'forced entry failure ULTRA-SECRET-USER-TEXT-999';
                        END;
                        $$ LANGUAGE plpgsql;
                        CREATE TRIGGER trg_fail_entry_probe
                        BEFORE INSERT ON app.meal_plan_entries
                        FOR EACH ROW EXECUTE FUNCTION app.fail_entry_probe();
                        """
                    )
                )
            try:
                j3 = uuid.UUID(
                    client.post(
                        "/api/meal-plans/generate",
                        headers=headers,
                        json={"ingredients": [secret]},
                    ).json()["id"]
                )
                execute_meal_plan_job(
                    j3,
                    db_runtime=runtime,
                    recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
                )
                b3 = client.get(f"/api/jobs/{j3}", headers=headers).json()
                assert b3["status"] == "failed"
                assert b3["meal_plan_id"] is None
                assert b3["error"]["code"] == "service_unavailable"
                assert secret not in json.dumps(b3)
            finally:
                with db_engine.begin() as conn:
                    conn.execute(
                        text("DROP TRIGGER IF EXISTS trg_fail_entry_probe ON app.meal_plan_entries")
                    )
                    conn.execute(text("DROP FUNCTION IF EXISTS app.fail_entry_probe()"))

    assert secret not in caplog.text
    assert "Traceback" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "JobTimeoutException" in caplog.text
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.meal_plans")).scalar_one() == 0


def test_plan_28_sessions_and_jobs_never_share_keys_and_rq_uses_json_only(
    test_redis_url: str,
) -> None:
    """PLAN-28, PLAN-06: session and RQ keys are disjoint; RQ stores JSON with only job_id."""
    with _clean_redis(test_redis_url) as r:
        session_store = SessionStore(test_redis_url)
        queue = RqJobQueue(test_redis_url)
        try:
            token = session_store.create(
                SessionData(
                    user=User(id=uuid.uuid4(), email="session-user@example.com"),
                    access_token="access-secret-token",
                    refresh_token="refresh-secret-token",
                    access_token_expires_at=datetime.now(UTC) + timedelta(minutes=10),
                )
            )
            job_id = uuid.uuid4()
            queue.enqueue(job_id)

            all_keys = {
                k.decode("utf-8") if isinstance(k, bytes) else str(k) for k in r.scan_iter("*")
            }
            session_keys = {k for k in all_keys if k.startswith("session:")}
            rq_keys = {k for k in all_keys if k.startswith("rq:")}
            assert session_keys
            assert rq_keys
            assert session_keys.isdisjoint(rq_keys)
            assert session_keys | rq_keys == all_keys

            rq_dump = _scan_all_rq_values(r)
            combined = json.dumps(rq_dump)
            assert str(job_id) in combined
            assert "session-user@example.com" not in combined
            assert "access-secret-token" not in combined
            assert "pickle" not in combined.lower()

            # Verify queued RQ job uses JSONSerializer, retries off, bounded timeout, TTLs=0.
            from rq.job import Job as RqJob
            from rq.serializers import JSONSerializer

            rq_job = RqJob.fetch(str(job_id), connection=r, serializer=JSONSerializer)
            # JSONSerializer round-trips args as a JSON list rather than a Python tuple.
            assert rq_job.args == [str(job_id)]
            assert rq_job.kwargs == {}
            assert rq_job.timeout == RQ_JOB_TIMEOUT_SECONDS
            assert 120 < RQ_JOB_TIMEOUT_SECONDS < 240
            assert rq_job.result_ttl == RQ_RESULT_TTL_SECONDS == 0
            assert rq_job.failure_ttl == RQ_FAILURE_TTL_SECONDS == 0
            assert not rq_job.retries_left
            assert session_store.get_with_raw(token) is not None
        finally:
            session_store.close()
            queue.close()


def test_worker_job_logs_gemini_summary_without_secrets(
    db_engine: Engine,
    test_database_url: URL,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """PLAN-11, REC-09: worker path emits app.ai.gemini summary via configure_app_logging."""
    from app.shared.logging import configure_app_logging

    configure_app_logging()
    meals = [
        {
            "day": d,
            "meal": m,
            "title": f"Day {d} {m}",
            "description": f"Meal {d} {m}.",
            "main_ingredients": ["tomato"],
        }
        for d in range(1, 8)
        for m in ("breakfast", "lunch", "dinner")
    ]
    payload = json.dumps({"title": "Logged Week", "meals": meals})

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps(
                {
                    "id": "int-w-1",
                    "status": "completed",
                    "steps": [
                        {"type": "model_output", "content": [{"type": "text", "text": payload}]}
                    ],
                    "usage": {
                        "total_input_tokens": 50,
                        "total_output_tokens": 200,
                        "total_thought_tokens": 10,
                        "total_tokens": 260,
                    },
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        key = _TestKey()
        queue = _RecordingQueue()
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=db_engine,
                job_queue=queue,
            )
            with TestClient(app) as client:
                job_id = uuid.UUID(
                    client.post(
                        "/api/meal-plans/generate",
                        headers=key.bearer_header(uuid.uuid4()),
                        json={"ingredients": ["worker-secret-tomato"]},
                    ).json()["id"]
                )
        execute_meal_plan_job(
            job_id,
            db_runtime=_make_db_runtime(test_database_url, db_engine),
            recipe_generator=GeminiRecipeGenerator(
                api_key="FAKE-WORKER-GEMINI-KEY",
                model="test-model",
                http_options=types.HttpOptions(
                    base_url=f"http://127.0.0.1:{int(server.server_address[1])}"
                ),
            ),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    err = capsys.readouterr().err
    gemini_lines = [line for line in err.splitlines() if "Gemini call" in line]
    assert len(gemini_lines) == 1
    assert "total_tokens=260" in gemini_lines[0]
    assert "FAKE-WORKER-GEMINI-KEY" not in err
    assert "worker-secret-tomato" not in err


def test_rq_job_queue_raises_job_queue_error_on_closed_port() -> None:
    """PLAN-03: RqJobQueue fails fast with JobQueueError when Redis is unreachable."""
    queue = RqJobQueue(
        f"redis://127.0.0.1:{get_closed_local_port()}/0",
        connect_timeout_seconds=0.5,
        socket_timeout_seconds=0.5,
    )
    try:
        with pytest.raises(JobQueueError):
            queue.enqueue(uuid.uuid4())
    finally:
        queue.close()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="RQ Worker requires POSIX fork() and runs on Linux/CI",
)
def test_real_rq_worker_end_to_end_and_redis_key_privacy(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-PLAN-01, PLAN-04, PLAN-06, PLAN-27, PLAN-28: real RQ Worker lifecycle on Linux."""
    from rq.queue import Queue
    from rq.serializers import JSONSerializer

    from app.worker.runner import create_worker

    monkeypatch.setenv("DATABASE_URL", test_database_url.render_as_string(hide_password=False))
    monkeypatch.setenv("REDIS_URL", test_redis_url)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("SAMPLE_PLAN_DELAY_SECONDS", "0")

    user_secret = "dragonfruit-rq-secret-777"
    key = _TestKey()
    with (
        _clean_redis(test_redis_url) as r,
        fake_jwks_server([key.public_jwk()]) as jwks,
    ):
        queue = RqJobQueue(test_redis_url)
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url, redis_url=test_redis_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers_a = key.bearer_header(uuid.uuid4())
        headers_b = key.bearer_header(uuid.uuid4())
        try:
            with TestClient(app) as client:
                # 1) Queued -> running -> succeeded with two concurrent workers.
                j_a = uuid.UUID(
                    client.post(
                        "/api/meal-plans/generate",
                        headers=headers_a,
                        json={"ingredients": [user_secret]},
                    ).json()["id"]
                )
                j_b = uuid.UUID(
                    client.post(
                        "/api/meal-plans/generate",
                        headers=headers_b,
                        json={"dietary_preferences": ["vegan"]},
                    ).json()["id"]
                )

                queued_dump = json.dumps(_scan_all_rq_values(r))
                assert str(j_a) in queued_dump
                assert user_secret not in queued_dump

                worker_cmd = [
                    sys.executable,
                    "-c",
                    "from app.worker.runner import run_worker; run_worker(burst=True)",
                ]
                backend_dir = Path(__file__).resolve().parents[1]
                worker_env = os.environ.copy()
                procs = [
                    subprocess.Popen(
                        worker_cmd,
                        cwd=backend_dir,
                        env=worker_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    for _ in range(2)
                ]
                outputs: list[tuple[int | None, str, str]] = []
                deadline = time.monotonic() + 30.0
                try:
                    for proc in procs:
                        stdout, stderr = proc.communicate(
                            timeout=max(0.1, deadline - time.monotonic())
                        )
                        outputs.append((proc.returncode, stdout, stderr))
                finally:
                    for proc in procs:
                        if proc.poll() is None:
                            proc.terminate()
                            try:
                                proc.wait(timeout=5.0)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                proc.wait(timeout=5.0)
                        for stream in (proc.stdout, proc.stderr):
                            if stream is not None:
                                with suppress(OSError):
                                    stream.close()

                for idx, (returncode, stdout, stderr) in enumerate(outputs, start=1):
                    assert returncode == 0, (
                        f"worker {idx} exited with {returncode}\n"
                        f"stdout:\n{stdout}\nstderr:\n{stderr}"
                    )

                done_a = client.get(f"/api/jobs/{j_a}", headers=headers_a).json()
                done_b = client.get(f"/api/jobs/{j_b}", headers=headers_b).json()
                assert done_a["status"] == "succeeded" and done_a["meal_plan_id"] is not None
                assert done_b["status"] == "succeeded" and done_b["meal_plan_id"] is not None

                after_ok = _scan_all_rq_values(r)
                assert not any(k.startswith("rq:job:") for k in after_ok)
                assert not any(k.startswith("rq:results:") for k in after_ok)
                assert user_secret not in json.dumps(after_ok)

                # 2) Running state check: inspect rq:* keys while a job is actually executing.
                j_inspect = uuid.uuid4()
                rq_q = Queue(MEAL_PLAN_QUEUE_NAME, connection=r, serializer=JSONSerializer)
                rq_q.enqueue(
                    "tests.test_meal_plan_jobs._inspect_running_rq_keys",
                    str(j_inspect),
                    test_redis_url,
                    job_id=str(j_inspect),
                    job_timeout=5,
                    result_ttl=0,
                    failure_ttl=0,
                )
                create_worker(test_redis_url).work(burst=True, logging_level="WARNING")
                assert r.get(f"test_probe:{j_inspect}") == b"clean"
                r.delete(f"test_probe:{j_inspect}")

                # 3) Unexpected exception: DB job becomes failed with internal_error, no Redis keys.
                j_fail = uuid.uuid4()
                with db_engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO app.generation_jobs "
                            "(id, user_id, status, input, created_at, started_at) "
                            "VALUES (:id, :user_id, 'running', '{}'::json, NOW(), NOW())"
                        ),
                        {"id": j_fail, "user_id": uuid.uuid4()},
                    )
                rq_q.enqueue(
                    "tests.test_meal_plan_jobs._boom_for_rq_test",
                    str(j_fail),
                    job_id=str(j_fail),
                    job_timeout=5,
                    result_ttl=0,
                    failure_ttl=0,
                )
                create_worker(test_redis_url).work(burst=True, logging_level="WARNING")
                after_fail = _scan_all_rq_values(r)
                assert not any(k.startswith("rq:job:") for k in after_fail)
                assert not any(k.startswith("rq:results:") for k in after_fail)
                assert "SECRET-BOOM" not in json.dumps(after_fail)
                assert "Traceback" not in json.dumps(after_fail)
                with db_engine.connect() as conn:
                    fail_row = conn.execute(
                        text("SELECT status, error FROM app.generation_jobs WHERE id = :id"),
                        {"id": j_fail},
                    ).one()
                assert fail_row[0] == "failed"
                assert fail_row[1]["code"] == "internal_error"

                # 4) RQ timeout interruption: DB job becomes failed with ai_timeout, no Redis keys.
                j_to = uuid.uuid4()
                with db_engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO app.generation_jobs "
                            "(id, user_id, status, input, created_at, started_at) "
                            "VALUES (:id, :user_id, 'running', '{}'::json, NOW(), NOW())"
                        ),
                        {"id": j_to, "user_id": uuid.uuid4()},
                    )
                rq_q.enqueue(
                    "tests.test_meal_plan_jobs._sleep_for_rq_timeout",
                    str(j_to),
                    job_id=str(j_to),
                    job_timeout=1,
                    result_ttl=0,
                    failure_ttl=0,
                )
                create_worker(test_redis_url).work(burst=True, logging_level="WARNING")
                after_timeout = _scan_all_rq_values(r)
                assert not any(k.startswith("rq:job:") for k in after_timeout)
                assert not any(k.startswith("rq:results:") for k in after_timeout)
                assert "Traceback" not in json.dumps(after_timeout)
                with db_engine.connect() as conn:
                    to_row = conn.execute(
                        text("SELECT status, error FROM app.generation_jobs WHERE id = :id"),
                        {"id": j_to},
                    ).one()
                assert to_row[0] == "failed"
                assert to_row[1]["code"] == "ai_timeout"
        finally:
            queue.close()


def _inspect_running_rq_keys(job_id: str, redis_url: str) -> None:
    client: redis.Redis = redis.Redis.from_url(redis_url, decode_responses=False)
    try:
        dump = json.dumps(_scan_all_rq_values(client))
        clean = (
            job_id in dump
            and "dragonfruit-rq-secret-777" not in dump
            and "Traceback" not in dump
            and "pickle" not in dump.lower()
        )
        client.set(f"test_probe:{job_id}", b"clean" if clean else b"leaked", ex=60)
    finally:
        client.close()


def _boom_for_rq_test(_job_id: str) -> None:
    raise RuntimeError("SECRET-BOOM-TRACEBACK-CHECK")


def _sleep_for_rq_timeout(_job_id: str) -> None:
    time.sleep(5.0)


def test_api_never_imports_rq_worker() -> None:
    """PLAN-27: app/api imports only rq.queue/rq.serializers, never rq.worker or rq.Worker."""
    api_dir = Path(__file__).resolve().parents[1] / "app" / "api"
    for path in api_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("rq.worker"), f"{path}: {alias.name}"
                    assert alias.name != "rq", f"{path}: use rq.queue directly"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("rq.worker"), f"{path}: {node.module}"
                assert node.module != "rq", f"{path}: import from rq.queue/rq.serializers directly"


def test_other_unique_violation_is_not_job_in_progress(
    db_engine: Engine,
    test_database_url: URL,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PLAN-02: only uq_generation_jobs_active_user becomes 409; other 23505 errors re-raise."""
    from sqlalchemy.exc import IntegrityError

    from app.db.session import create_session_factory
    from app.domain.jobs import start_meal_plan_job

    existing_id = uuid.uuid4()
    user_id = uuid.uuid4()
    with db_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO app.generation_jobs "
                "(id, user_id, status, input, created_at) "
                "VALUES (:id, :user_id, 'succeeded', '{}'::json, NOW())"
            ),
            {"id": existing_id, "user_id": user_id},
        )

    monkeypatch.setattr("app.domain.jobs.uuid4", lambda: existing_id)

    session_factory = create_session_factory(db_engine)
    with session_factory() as session, pytest.raises(IntegrityError):
        start_meal_plan_job(
            session,
            user_id=user_id,
            request=GenerateMealPlanRequest(ingredients=["tomato"]),
            enqueue_job=lambda _jid: None,
        )

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=_RecordingQueue(),
        )
        with TestClient(app, raise_server_exceptions=False) as client:
            resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(user_id),
                json={"ingredients": ["tomato"]},
            )
    _assert_error(resp, status_code=500, code="internal_error")


def test_rq_job_queue_tries_failed_connection_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PLAN-03: redis-py retries are disabled so a failed connect tries exactly once."""
    for error in (ConnectionRefusedError("refused"), TimeoutError("timed out")):
        attempts = 0

        def _fail_connect(_self: Any, _err: Exception = error) -> Any:
            nonlocal attempts
            attempts += 1
            raise _err

        monkeypatch.setattr(redis.connection.Connection, "_connect", _fail_connect)
        queue = RqJobQueue(
            "redis://127.0.0.1:56379/0",
            connect_timeout_seconds=0.5,
            socket_timeout_seconds=0.5,
        )
        try:
            retry_policy = queue._client.get_retry()
            assert retry_policy is not None
            assert retry_policy.get_retries() == 0
            with pytest.raises(JobQueueError):
                queue.enqueue(uuid.uuid4())
            assert attempts == 1
        finally:
            queue.close()


def test_enqueue_failure_logs_exception_class_name_without_text(
    db_engine: Engine,
    test_database_url: URL,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """PLAN-03, GEN-08: enqueue failure logs only the exception class name, never its text."""
    secret_text = "secret-redis-error-text"
    key = _TestKey()
    queue = _RecordingQueue(error=JobQueueError(secret_text))

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        with (
            TestClient(app) as client,
            caplog.at_level(logging.WARNING, logger="app.domain.jobs"),
        ):
            resp = client.post(
                "/api/meal-plans/generate",
                headers=key.bearer_header(uuid.uuid4()),
                json={"ingredients": ["tomato"]},
            )

    _assert_error(resp, status_code=503, code="service_unavailable")
    assert "Failed to enqueue meal plan job" in caplog.text
    assert "JobQueueError" in caplog.text
    assert secret_text not in caplog.text
