import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import IntegrityError

from app.ai.interface import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    MealRecipeRequest,
)
from app.ai.sample import SampleRecipeGenerator
from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.session import DatabaseRuntime, create_db_engine, create_session_factory
from app.db.settings import DatabaseSettings
from app.domain.jobs import execute_meal_plan_job
from app.domain.recipes import delete_recipe as domain_delete_recipe
from app.shared.schemas import Diet, GenerateMealPlanRequest, GenerateRecipesRequest, MealType
from tests.helpers import fake_jwks_server, valid_claims


class _TestKey:
    def __init__(self, kid: str = "meal-plan-key") -> None:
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
    def __init__(self) -> None:
        self.enqueued: list[uuid.UUID] = []

    def enqueue(self, job_id: uuid.UUID) -> None:
        self.enqueued.append(job_id)

    def close(self) -> None:
        return


class _TrackingGenerator:
    """Wraps SampleRecipeGenerator to count calls, inject hooks, or simulate failures."""

    def __init__(
        self,
        *,
        on_recipe_call: Any | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._sample = SampleRecipeGenerator(plan_delay_seconds=0.0)
        self._on_recipe_call = on_recipe_call
        self._error = error
        self._lock = threading.Lock()
        self.recipe_calls: list[GenerateRecipesRequest | MealRecipeRequest] = []

    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Any = (),
    ) -> Any:
        _ = inspiration
        with self._lock:
            self.recipe_calls.append(request)
        if self._on_recipe_call is not None:
            self._on_recipe_call(request)
        if self._error is not None:
            raise self._error
        return await self._sample.generate_recipes(request)

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> Any:
        return await self._sample.generate_meal_plan(request)


def _make_settings(auth_url: str, database_url: URL) -> ApiSettings:
    return ApiSettings(
        database=DatabaseSettings(url=database_url),
        auth_url=auth_url,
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


@contextmanager
def _capture_sql(engine: Engine) -> Any:
    statements: list[str] = []

    def _listener(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def _insert_raw_plan(
    engine: Engine,
    *,
    user_id: uuid.UUID,
    title: str = "Weekly Plan",
    dietary_preferences: list[str] | None = None,
    servings: int = 2,
    created_at: datetime | None = None,
    plan_id: uuid.UUID | None = None,
    entry_insert_order: list[tuple[int, str]] | None = None,
) -> tuple[uuid.UUID, dict[tuple[int, str], uuid.UUID]]:
    pid = uuid.uuid4() if plan_id is None else plan_id
    ts = datetime.now(UTC) if created_at is None else created_at
    diets = [] if dietary_preferences is None else dietary_preferences
    order = (
        entry_insert_order
        if entry_insert_order is not None
        else [(day, meal.value) for day in range(1, 8) for meal in MealType]
    )
    entry_ids: dict[tuple[int, str], uuid.UUID] = {}
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.meal_plans
                    (id, user_id, title, dietary_preferences, servings, created_at)
                VALUES (:id, :user_id, :title, :diets, :servings, :created_at)
                """
            ),
            {
                "id": pid,
                "user_id": user_id,
                "title": title,
                "diets": diets,
                "servings": servings,
                "created_at": ts,
            },
        )
        for day, meal in order:
            eid = uuid.uuid4()
            entry_ids[(day, meal)] = eid
            conn.execute(
                text(
                    """
                    INSERT INTO app.meal_plan_entries
                        (id, meal_plan_id, day, meal, title, description, recipe_id)
                    VALUES
                        (:id, :plan_id, :day, :meal, :title, :description, NULL)
                    """
                ),
                {
                    "id": eid,
                    "plan_id": pid,
                    "day": day,
                    "meal": meal,
                    "title": f"Day {day} {meal.title()} Tomato Skillet",
                    "description": f"Simple {meal} dish for day {day}.",
                },
            )
    return pid, entry_ids


def _expected_slot_order() -> list[tuple[int, str]]:
    return [(day, meal) for day in range(1, 8) for meal in ("breakfast", "lunch", "dinner")]


# ---------------------------------------------------------------------------
# Reading & listing plans (AC-PLAN-01, PLAN-13)
# ---------------------------------------------------------------------------


def test_ac_plan_01_generate_run_and_read_plan_via_api(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-01, PLAN-13: list omits entries and get returns 21 sorted meals."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    db_runtime = DatabaseRuntime(DatabaseSettings(url=test_database_url), engine=db_engine)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            start = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={
                    "ingredients": ["tomato", "lentils"],
                    "dietary_preferences": ["vegan"],
                    "servings": 4,
                },
            )
            assert start.status_code == 202
            job_id = uuid.UUID(start.json()["id"])

            execute_meal_plan_job(
                job_id,
                db_runtime=db_runtime,
                recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
            )

            job_resp = client.get(f"/api/jobs/{job_id}", headers=headers)
            assert job_resp.status_code == 200
            job_body = job_resp.json()
            assert job_body["status"] == "succeeded"
            plan_id = job_body["meal_plan_id"]
            assert plan_id is not None

            listed = client.get("/api/meal-plans", headers=headers)
            assert listed.status_code == 200
            list_body = listed.json()
            assert list_body["page"] == 1
            assert list_body["page_size"] == 20
            assert list_body["total"] == 1
            assert len(list_body["items"]) == 1
            summary = list_body["items"][0]
            assert set(summary.keys()) == {
                "id",
                "title",
                "dietary_preferences",
                "servings",
                "created_at",
            }
            assert "entries" not in summary
            assert summary["id"] == plan_id
            assert summary["dietary_preferences"] == ["vegan"]
            assert summary["servings"] == 4

            fetched = client.get(f"/api/meal-plans/{plan_id}", headers=headers)
            assert fetched.status_code == 200
            plan = fetched.json()
            assert plan["id"] == plan_id
            assert plan["title"] == summary["title"]
            assert plan["dietary_preferences"] == ["vegan"]
            assert plan["servings"] == 4
            assert plan["created_at"] == summary["created_at"]
            created_at = datetime.fromisoformat(plan["created_at"])
            assert created_at.tzinfo is not None and created_at.utcoffset() == timedelta(0)

            entries = plan["entries"]
            assert len(entries) == 21
            assert [(e["day"], e["meal"]) for e in entries] == _expected_slot_order()
            assert all(e["recipe_id"] is None for e in entries)


def test_get_meal_plan_orders_meals_breakfast_lunch_dinner_not_alphabetical(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-13: meals per day are ordered breakfast, lunch, dinner (never dinner < lunch)."""
    key = _TestKey()
    user_id = uuid.uuid4()
    # Insert deliberately scrambled (reverse days, dinner -> breakfast -> lunch).
    scrambled = [
        (day, meal) for day in range(7, 0, -1) for meal in ("dinner", "breakfast", "lunch")
    ]
    plan_id, _ = _insert_raw_plan(
        db_engine,
        user_id=user_id,
        title="Scrambled Plan",
        entry_insert_order=scrambled,
    )

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
        )
        with TestClient(app) as client:
            resp = client.get(f"/api/meal-plans/{plan_id}", headers=key.bearer_header(user_id))

    assert resp.status_code == 200
    slots = [(entry["day"], entry["meal"]) for entry in resp.json()["entries"]]
    assert slots == _expected_slot_order()


def test_list_meal_plans_pagination_tiebreak_and_validation(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-13, GEN-05: newest first, stable id tie-break, past-end empty, 422 on bad params."""
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    base = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)

    created_ids: list[uuid.UUID] = []
    for idx in range(25):
        pid, _ = _insert_raw_plan(
            db_engine,
            user_id=user_a,
            title=f"Plan {idx:02d}",
            created_at=base + timedelta(minutes=idx),
        )
        created_ids.append(pid)

    # Another user's plan must never leak into items or total.
    _insert_raw_plan(
        db_engine, user_id=user_b, title="Other Plan", created_at=base + timedelta(hours=2)
    )

    tie_user = uuid.uuid4()
    tie_time = datetime(2026, 5, 1, 8, 0, tzinfo=UTC)
    tie_ids = [
        _insert_raw_plan(db_engine, user_id=tie_user, title=f"Tie {i}", created_at=tie_time)[0]
        for i in range(6)
    ]

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers_a = key.bearer_header(user_a)
        headers_tie = key.bearer_header(tie_user)
        with TestClient(app) as client:
            p1 = client.get("/api/meal-plans", headers=headers_a).json()
            assert p1["page"] == 1 and p1["page_size"] == 20 and p1["total"] == 25
            assert [i["id"] for i in p1["items"]] == [str(pid) for pid in reversed(created_ids[5:])]

            p2 = client.get("/api/meal-plans?page=2&page_size=20", headers=headers_a).json()
            assert p2["page"] == 2 and p2["page_size"] == 20 and p2["total"] == 25
            assert [i["id"] for i in p2["items"]] == [str(pid) for pid in reversed(created_ids[:5])]

            p3 = client.get("/api/meal-plans?page=3&page_size=20", headers=headers_a).json()
            assert p3 == {"items": [], "page": 3, "page_size": 20, "total": 25}

            far = client.get("/api/meal-plans?page=10000&page_size=100", headers=headers_a).json()
            assert far == {"items": [], "page": 10000, "page_size": 100, "total": 25}

            seen_tie: list[str] = []
            for page in (1, 2, 3):
                body = client.get(
                    f"/api/meal-plans?page={page}&page_size=2", headers=headers_tie
                ).json()
                assert body["total"] == 6
                seen_tie.extend(i["id"] for i in body["items"])
            assert seen_tie == [str(pid) for pid in sorted(tie_ids)]

            for query, field in (
                ("page=0", "page"),
                ("page=10001", "page"),
                ("page=bad", "page"),
                ("page_size=0", "page_size"),
                ("page_size=101", "page_size"),
                ("page_size=bad", "page_size"),
            ):
                resp = client.get(f"/api/meal-plans?{query}", headers=headers_a)
                body = _assert_error(resp, status_code=422, code="validation_error")
                assert field in {f["field"] for f in body["fields"]}


def test_list_meal_plans_uses_fixed_query_count(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-13: listing plans uses the same fixed query count for 1 plan and 20 plans (<= 2)."""
    user_one = uuid.uuid4()
    user_twenty = uuid.uuid4()
    base = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)

    _insert_raw_plan(db_engine, user_id=user_one, created_at=base)
    for idx in range(20):
        _insert_raw_plan(db_engine, user_id=user_twenty, created_at=base + timedelta(seconds=idx))

    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        with TestClient(app) as client:
            with _capture_sql(db_engine) as q1:
                r1 = client.get("/api/meal-plans", headers=key.bearer_header(user_one))
            with _capture_sql(db_engine) as q20:
                r20 = client.get("/api/meal-plans", headers=key.bearer_header(user_twenty))

    assert r1.status_code == 200 and len(r1.json()["items"]) == 1
    assert r20.status_code == 200 and len(r20.json()["items"]) == 20
    assert len(q1) == len(q20)
    assert len(q1) <= 2


# ---------------------------------------------------------------------------
# Deleting plans (PLAN-14)
# ---------------------------------------------------------------------------


def test_delete_meal_plan_single_statement_keeps_recipe_and_nulls_job_plan_id(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-14, AC-PLAN-09: delete is 1 scoped statement; recipe stays; job row has null plan ID."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    db_runtime = DatabaseRuntime(DatabaseSettings(url=test_database_url), engine=db_engine)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            job_queue=queue,
            recipe_generator_factory=lambda _s: _TrackingGenerator(),
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            job_id = uuid.UUID(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": ["tomato"], "dietary_preferences": ["vegan"]},
                ).json()["id"]
            )
            execute_meal_plan_job(
                job_id,
                db_runtime=db_runtime,
                recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
            )
            plan_id = client.get(f"/api/jobs/{job_id}", headers=headers).json()["meal_plan_id"]
            entry_id = client.get(f"/api/meal-plans/{plan_id}", headers=headers).json()["entries"][
                0
            ]["id"]

            recipe_resp = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert recipe_resp.status_code == 200
            recipe_id = recipe_resp.json()["id"]

            with _capture_sql(db_engine) as statements:
                del_resp = client.delete(f"/api/meal-plans/{plan_id}", headers=headers)

            assert del_resp.status_code == 204
            assert del_resp.content == b""
            delete_stmts = [s for s in statements if s.lstrip().upper().startswith("DELETE")]
            assert len(delete_stmts) == 1
            assert "user_id" in delete_stmts[0]
            assert "meal_plans.id" in delete_stmts[0]

            # Plan is gone, linked recipe stays, finished job keeps row with meal_plan_id=None.
            _assert_error(
                client.get(f"/api/meal-plans/{plan_id}", headers=headers),
                status_code=404,
                code="not_found",
            )
            assert client.get(f"/api/recipes/{recipe_id}", headers=headers).status_code == 200
            job_after = client.get(f"/api/jobs/{job_id}", headers=headers)
            assert job_after.status_code == 200
            assert job_after.json()["status"] == "succeeded"
            assert job_after.json()["meal_plan_id"] is None

    with db_engine.connect() as conn:
        entry_count = conn.execute(
            text("SELECT COUNT(*) FROM app.meal_plan_entries WHERE meal_plan_id = :pid"),
            {"pid": uuid.UUID(plan_id)},
        ).scalar_one()
        assert entry_count == 0


def test_concurrent_delete_meal_plan_returns_204_and_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-14: two concurrent deletes return one 204 and one 404, never 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, _ = _insert_raw_plan(db_engine, user_id=user_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(user_id)
        barrier = threading.Barrier(2)

        def _do_delete(_: int) -> int:
            with TestClient(app) as client:
                barrier.wait(timeout=5.0)
                return client.delete(f"/api/meal-plans/{plan_id}", headers=headers).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(_do_delete, range(2)))

    assert statuses == [204, 404]


# ---------------------------------------------------------------------------
# Isolation & auth across all 5 operations (AC-PLAN-07)
# ---------------------------------------------------------------------------


def test_ac_plan_07_other_user_and_wrong_plan_entry_give_identical_404(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-07, GEN-02: other user's plan or cross-plan entry gives exact same 404 as missing."""
    key = _TestKey()
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    missing_plan_id = uuid.uuid4()
    missing_entry_id = uuid.uuid4()

    plan_a, entries_a = _insert_raw_plan(db_engine, user_id=owner_id, title="Owner Plan A")
    plan_b, entries_b = _insert_raw_plan(db_engine, user_id=owner_id, title="Owner Plan B")
    entry_a = entries_a[(1, "breakfast")]
    entry_b = entries_b[(1, "breakfast")]

    gen = _TrackingGenerator()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        owner_headers = key.bearer_header(owner_id)
        other_headers = key.bearer_header(other_id)
        with TestClient(app) as client:
            # Link a recipe to Owner Plan A's entry so unlink/delete must not touch it.
            linked = client.post(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=owner_headers,
            )
            assert linked.status_code == 200
            recipe_id = linked.json()["id"]
            assert len(gen.recipe_calls) == 1

            # List hides owner's plans from other user.
            assert client.get("/api/meal-plans", headers=other_headers).json() == {
                "items": [],
                "page": 1,
                "page_size": 20,
                "total": 0,
            }

            # GET plan: other user == missing.
            get_other = client.get(f"/api/meal-plans/{plan_a}", headers=other_headers)
            get_missing = client.get(f"/api/meal-plans/{missing_plan_id}", headers=other_headers)
            _assert_error(get_other, status_code=404, code="not_found")
            assert get_other.json() == get_missing.json()

            # DELETE plan: other user == missing.
            del_other = client.delete(f"/api/meal-plans/{plan_a}", headers=other_headers)
            del_missing = client.delete(f"/api/meal-plans/{missing_plan_id}", headers=other_headers)
            _assert_error(del_other, status_code=404, code="not_found")
            assert del_other.json() == del_missing.json()

            # POST entry recipe: other user == missing, AND same-user wrong-plan entry == missing.
            post_missing = client.post(
                f"/api/meal-plans/{missing_plan_id}/entries/{missing_entry_id}/recipe",
                headers=other_headers,
            )
            _assert_error(post_missing, status_code=404, code="not_found")
            post_other = client.post(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=other_headers,
            )
            assert post_other.status_code == 404 and post_other.json() == post_missing.json()
            post_cross_same_user = client.post(
                f"/api/meal-plans/{plan_a}/entries/{entry_b}/recipe",
                headers=owner_headers,
            )
            assert (
                post_cross_same_user.status_code == 404
                and post_cross_same_user.json() == post_missing.json()
            )
            post_cross_other_plan = client.post(
                f"/api/meal-plans/{plan_b}/entries/{entry_a}/recipe",
                headers=other_headers,
            )
            assert (
                post_cross_other_plan.status_code == 404
                and post_cross_other_plan.json() == post_missing.json()
            )

            # DELETE entry recipe: other user == missing, AND same-user wrong-plan entry == missing.
            unlink_missing = client.delete(
                f"/api/meal-plans/{missing_plan_id}/entries/{missing_entry_id}/recipe",
                headers=other_headers,
            )
            _assert_error(unlink_missing, status_code=404, code="not_found")
            unlink_other = client.delete(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=other_headers,
            )
            assert unlink_other.status_code == 404 and unlink_other.json() == unlink_missing.json()
            unlink_cross_same_user = client.delete(
                f"/api/meal-plans/{plan_a}/entries/{entry_b}/recipe",
                headers=owner_headers,
            )
            assert (
                unlink_cross_same_user.status_code == 404
                and unlink_cross_same_user.json() == unlink_missing.json()
            )

            # No extra AI call was made and owner's plan/link stayed intact.
            assert len(gen.recipe_calls) == 1
            owner_plan = client.get(f"/api/meal-plans/{plan_a}", headers=owner_headers).json()
            assert owner_plan["entries"][0]["recipe_id"] == recipe_id


def test_meal_plan_endpoints_require_auth_and_validate_uuids(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """GEN-03, GEN-04: all 5 endpoints require auth and reject invalid UUID path parameters."""
    key = _TestKey()
    uid = uuid.uuid4()
    pid = uuid.uuid4()
    eid = uuid.uuid4()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(settings=_make_settings(jwks.url, test_database_url), db_engine=db_engine)
        headers = key.bearer_header(uid)
        with TestClient(app) as client:
            for resp in (
                client.get("/api/meal-plans"),
                client.get(f"/api/meal-plans/{pid}"),
                client.delete(f"/api/meal-plans/{pid}"),
                client.post(f"/api/meal-plans/{pid}/entries/{eid}/recipe"),
                client.delete(f"/api/meal-plans/{pid}/entries/{eid}/recipe"),
            ):
                _assert_error(resp, status_code=401, code="not_authenticated")

            for resp, expected_field in (
                (client.get("/api/meal-plans/bad-id", headers=headers), "plan_id"),
                (client.delete("/api/meal-plans/bad-id", headers=headers), "plan_id"),
                (
                    client.post(f"/api/meal-plans/bad-id/entries/{eid}/recipe", headers=headers),
                    "plan_id",
                ),
                (
                    client.post(f"/api/meal-plans/{pid}/entries/bad-id/recipe", headers=headers),
                    "entry_id",
                ),
                (
                    client.delete(f"/api/meal-plans/bad-id/entries/{eid}/recipe", headers=headers),
                    "plan_id",
                ),
                (
                    client.delete(f"/api/meal-plans/{pid}/entries/bad-id/recipe", headers=headers),
                    "entry_id",
                ),
            ):
                body = _assert_error(resp, status_code=422, code="validation_error")
                assert expected_field in {f["field"] for f in body["fields"]}


# ---------------------------------------------------------------------------
# Entry recipe generation, concurrency, GEN-07, races, errors (AC-PLAN-08, PLAN-15)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dietary_preferences", "servings"),
    [
        ([], 2),
        (["vegan", "gluten_free"], 4),
    ],
)
def test_create_entry_recipe_passes_meal_preferences_and_returns_cached_recipe(
    db_engine: Engine,
    test_database_url: URL,
    dietary_preferences: list[str],
    servings: int,
) -> None:
    """AC-PLAN-08, PLAN-15: generates one recipe, saves/links it, and skips AI on repeat."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(
        db_engine,
        user_id=user_id,
        dietary_preferences=dietary_preferences,
        servings=servings,
    )
    entry_id = entries[(1, "lunch")]
    gen = _TrackingGenerator()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            first = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert first.status_code == 200
            recipe = first.json()
            assert recipe["dietary_tags"] == dietary_preferences
            assert recipe["rating"] is None

            assert len(gen.recipe_calls) == 1
            ai_req = gen.recipe_calls[0]
            assert isinstance(ai_req, MealRecipeRequest)
            assert ai_req.title == "Day 1 Lunch Tomato Skillet"
            assert ai_req.description == "Simple lunch dish for day 1."
            assert ai_req.dietary_preferences == [Diet(d) for d in dietary_preferences]
            assert ai_req.servings == servings
            assert ai_req.count == 1

            # Calling again returns the exact same recipe without calling AI.
            second = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert second.status_code == 200
            assert second.json() == recipe
            assert len(gen.recipe_calls) == 1

            plan = client.get(f"/api/meal-plans/{plan_id}", headers=headers).json()
            lunch_entry = next(e for e in plan["entries"] if e["id"] == str(entry_id))
            assert lunch_entry["recipe_id"] == recipe["id"]
            assert client.get(f"/api/recipes/{recipe['id']}", headers=headers).json() == recipe


def test_create_entry_recipe_holds_no_db_connection_during_ai_call(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """GEN-07, PLAN-15: zero database connections are checked out while awaiting AI."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(db_engine, user_id=user_id)
    entry_id = entries[(1, "dinner")]

    dedicated_engine = create_db_engine(database_url=test_database_url)
    checked_out_during_ai: list[int] = []

    def _inspect_pool(_req: object) -> None:
        checked_out_during_ai.append(dedicated_engine.pool.checkedout())  # type: ignore[attr-defined]

    try:
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=dedicated_engine,
                recipe_generator_factory=lambda _s: _TrackingGenerator(
                    on_recipe_call=_inspect_pool
                ),
            )
            with TestClient(app) as client:
                resp = client.post(
                    f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                    headers=key.bearer_header(user_id),
                )
        assert resp.status_code == 200
        assert checked_out_during_ai == [0]
    finally:
        dedicated_engine.dispose()


def test_ac_plan_08_concurrent_entry_recipe_requests_save_once_and_return_same(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-08, PLAN-15: concurrent requests on real connections save 1 recipe and return it."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(
        db_engine,
        user_id=user_id,
        dietary_preferences=["vegan"],
    )
    entry_id = entries[(2, "dinner")]
    both_in_ai = threading.Barrier(2)

    dedicated_engine = create_db_engine(database_url=test_database_url)
    gen = _TrackingGenerator(on_recipe_call=lambda _req: both_in_ai.wait(timeout=10.0))

    try:
        with fake_jwks_server([key.public_jwk()]) as jwks:
            app = create_app(
                settings=_make_settings(jwks.url, test_database_url),
                db_engine=dedicated_engine,
                recipe_generator_factory=lambda _s: gen,
            )
            headers = key.bearer_header(user_id)

            def _call(_: int) -> tuple[int, dict[str, Any]]:
                with TestClient(app) as client:
                    resp = client.post(
                        f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                        headers=headers,
                    )
                    return resp.status_code, resp.json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(_call, range(2)))

            assert len(gen.recipe_calls) == 2
            assert results[0][0] == 200 and results[1][0] == 200
            assert results[0][1] == results[1][1]
            saved_id = results[0][1]["id"]

            # 3rd call must return the saved recipe without invoking AI again.
            with TestClient(app) as client:
                third = client.post(
                    f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                    headers=headers,
                )
            assert third.status_code == 200
            assert third.json() == results[0][1]
            assert len(gen.recipe_calls) == 2

        with db_engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM app.recipes")).scalar_one()
            linked_id = conn.execute(
                text("SELECT recipe_id FROM app.meal_plan_entries WHERE id = :eid"),
                {"eid": entry_id},
            ).scalar_one()
        assert count == 1
        assert str(linked_id) == saved_id
    finally:
        dedicated_engine.dispose()


def test_create_entry_recipe_plan_deleted_during_ai_returns_404_and_saves_nothing(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-15: if the plan is deleted while AI runs, answer 404 and save zero recipes."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(db_engine, user_id=user_id)
    entry_id = entries[(3, "breakfast")]
    headers = key.bearer_header(user_id)

    def _delete_plan_on_separate_conn(_req: object) -> None:
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            with other_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.meal_plans WHERE id = :pid AND user_id = :uid"),
                    {"pid": plan_id, "uid": user_id},
                )
        finally:
            other_engine.dispose()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: _TrackingGenerator(
                on_recipe_call=_delete_plan_on_separate_conn
            ),
        )
        with TestClient(app) as client:
            resp = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )

    _assert_error(resp, status_code=404, code="not_found")
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.recipes")).scalar_one() == 0


def test_create_entry_recipe_recovers_when_recipe_unlinked_and_deleted_in_step_1(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-15: if linked recipe is unlinked and deleted between Step 1 reads, no 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(db_engine, user_id=user_id)
    entry_id = entries[(1, "breakfast")]
    headers = key.bearer_header(user_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: _TrackingGenerator(),
        )
        with TestClient(app) as client:
            initial = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert initial.status_code == 200
            old_recipe_id = uuid.UUID(initial.json()["id"])

            from app.db.recipes import get_recipe_by_id as real_get_recipe_by_id

            triggered = False

            def _unlink_and_delete_once(
                session: Any, *, user_id: uuid.UUID, recipe_id: uuid.UUID
            ) -> Any:
                nonlocal triggered
                if not triggered:
                    triggered = True
                    other_engine = create_db_engine(database_url=test_database_url)
                    try:
                        with other_engine.begin() as conn:
                            conn.execute(
                                text(
                                    "UPDATE app.meal_plan_entries SET recipe_id = NULL "
                                    "WHERE id = :eid"
                                ),
                                {"eid": entry_id},
                            )
                            conn.execute(
                                text("DELETE FROM app.recipes WHERE id = :rid"),
                                {"rid": old_recipe_id},
                            )
                    finally:
                        other_engine.dispose()
                return real_get_recipe_by_id(session, user_id=user_id, recipe_id=recipe_id)

            with patch(
                "app.domain.meal_plans.get_recipe_by_id",
                side_effect=_unlink_and_delete_once,
            ):
                recovered = client.post(
                    f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                    headers=headers,
                )

    assert triggered is True
    assert recovered.status_code == 200
    assert uuid.UUID(recovered.json()["id"]) != old_recipe_id
    with db_engine.connect() as conn:
        linked_id = conn.execute(
            text("SELECT recipe_id FROM app.meal_plan_entries WHERE id = :eid"),
            {"eid": entry_id},
        ).scalar_one()
    assert str(linked_id) == recovered.json()["id"]


def test_create_entry_recipe_recovers_when_winner_unlinked_and_deleted_in_step_3(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-15: loser recovers without 500 when winner is unlinked+deleted before read."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(db_engine, user_id=user_id)
    entry_id = entries[(4, "lunch")]
    headers = key.bearer_header(user_id)
    winner_recipe_id: list[uuid.UUID] = []

    def _seed_winner_during_ai(_req: object) -> None:
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            rid = uuid.uuid4()
            winner_recipe_id.append(rid)
            with other_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO app.recipes
                            (id, user_id, title, instructions, dietary_tags,
                             servings, total_minutes, created_at)
                        VALUES
                            (:rid, :uid, 'Winner', 'Cook.', ARRAY[]::text[], 2, 10, NOW())
                        """
                    ),
                    {"rid": rid, "uid": user_id},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO app.recipe_ingredients (recipe_id, position, name, quantity)
                        VALUES (:rid, 1, 'salt', '1 tsp')
                        """
                    ),
                    {"rid": rid},
                )
                conn.execute(
                    text("UPDATE app.meal_plan_entries SET recipe_id = :rid WHERE id = :eid"),
                    {"rid": rid, "eid": entry_id},
                )
        finally:
            other_engine.dispose()

    from app.db.recipes import get_recipe_by_id as real_get_recipe_by_id

    triggered = False

    def _drop_winner_before_read(session: Any, *, user_id: uuid.UUID, recipe_id: uuid.UUID) -> Any:
        nonlocal triggered
        if not triggered:
            triggered = True
            other_engine = create_db_engine(database_url=test_database_url)
            try:
                with other_engine.begin() as conn:
                    conn.execute(
                        text("UPDATE app.meal_plan_entries SET recipe_id = NULL WHERE id = :eid"),
                        {"eid": entry_id},
                    )
                    conn.execute(
                        text("DELETE FROM app.recipes WHERE id = :rid"),
                        {"rid": winner_recipe_id[0]},
                    )
            finally:
                other_engine.dispose()
        return real_get_recipe_by_id(session, user_id=user_id, recipe_id=recipe_id)

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: _TrackingGenerator(
                on_recipe_call=_seed_winner_during_ai
            ),
        )
        with (
            patch("app.domain.meal_plans.get_recipe_by_id", side_effect=_drop_winner_before_read),
            TestClient(app) as client,
        ):
            recovered = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )

    assert triggered is True
    assert recovered.status_code == 200
    assert uuid.UUID(recovered.json()["id"]) != winner_recipe_id[0]
    with db_engine.connect() as conn:
        linked_id = conn.execute(
            text("SELECT recipe_id FROM app.meal_plan_entries WHERE id = :eid"),
            {"eid": entry_id},
        ).scalar_one()
    assert str(linked_id) == recovered.json()["id"]


@pytest.mark.parametrize(
    ("exc", "expected_status", "expected_code"),
    [
        (AiInvalidResponseError("secret-bad"), 502, "ai_invalid_response"),
        (AiUnavailableError("secret-down"), 503, "ai_unavailable"),
        (AiTimeoutError("secret-slow"), 504, "ai_timeout"),
    ],
)
def test_create_entry_recipe_maps_ai_errors_and_saves_nothing(
    db_engine: Engine,
    test_database_url: URL,
    exc: Exception,
    expected_status: int,
    expected_code: str,
) -> None:
    """PLAN-15, REC-08: AI errors match generateRecipes status/codes and leave DB untouched."""
    key = _TestKey()
    user_id = uuid.uuid4()
    plan_id, entries = _insert_raw_plan(db_engine, user_id=user_id)
    entry_id = entries[(5, "dinner")]

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: _TrackingGenerator(error=exc),
        )
        with TestClient(app) as client:
            resp = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=key.bearer_header(user_id),
            )

    body = _assert_error(resp, status_code=expected_status, code=expected_code)
    assert body["fields"] == []
    assert "secret-" not in body["message"]
    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.recipes")).scalar_one() == 0
        linked = conn.execute(
            text("SELECT recipe_id FROM app.meal_plan_entries WHERE id = :eid"),
            {"eid": entry_id},
        ).scalar_one()
        assert linked is None


# ---------------------------------------------------------------------------
# Unlinking & deleting linked recipes (AC-PLAN-09, PLAN-16, PLAN-17)
# ---------------------------------------------------------------------------


def test_ac_plan_09_delete_linked_recipe_409_then_unlink_or_delete_plan_allows_delete(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """AC-PLAN-09, PLAN-14, PLAN-16, PLAN-17: linked recipe is 409; unlink is 204 even if empty."""
    key = _TestKey()
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    plan_a, entries_a = _insert_raw_plan(db_engine, user_id=owner_id, title="Plan A")
    plan_b, entries_b = _insert_raw_plan(db_engine, user_id=owner_id, title="Plan B")
    entry_a = entries_a[(1, "breakfast")]
    entry_b = entries_b[(1, "dinner")]

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: _TrackingGenerator(),
        )
        owner_headers = key.bearer_header(owner_id)
        other_headers = key.bearer_header(other_id)
        with TestClient(app) as client:
            r1 = client.post(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=owner_headers,
            ).json()["id"]
            r2 = client.post(
                f"/api/meal-plans/{plan_b}/entries/{entry_b}/recipe",
                headers=owner_headers,
            ).json()["id"]

            # Owner gets 409 recipe_in_use while linked.
            blocked = client.delete(f"/api/recipes/{r1}", headers=owner_headers)
            body = _assert_error(blocked, status_code=409, code="recipe_in_use")
            assert body["fields"] == []
            assert client.get(f"/api/recipes/{r1}", headers=owner_headers).status_code == 200

            # Another user still gets exact same 404 as missing, never 409.
            other_del = client.delete(f"/api/recipes/{r1}", headers=other_headers)
            missing_del = client.delete(f"/api/recipes/{uuid.uuid4()}", headers=other_headers)
            _assert_error(other_del, status_code=404, code="not_found")
            assert other_del.json() == missing_del.json()

            # Unlink returns 204 and keeps the recipe saved; unlinking again is also 204.
            unlink_1 = client.delete(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=owner_headers,
            )
            assert unlink_1.status_code == 204 and unlink_1.content == b""
            assert client.get(f"/api/recipes/{r1}", headers=owner_headers).status_code == 200

            unlink_2 = client.delete(
                f"/api/meal-plans/{plan_a}/entries/{entry_a}/recipe",
                headers=owner_headers,
            )
            assert unlink_2.status_code == 204 and unlink_2.content == b""

            # Now r1 can be deleted.
            assert client.delete(f"/api/recipes/{r1}", headers=owner_headers).status_code == 204
            _assert_error(
                client.get(f"/api/recipes/{r1}", headers=owner_headers),
                status_code=404,
                code="not_found",
            )

            # Deleting plan_b frees r2 so it can also be deleted.
            _assert_error(
                client.delete(f"/api/recipes/{r2}", headers=owner_headers),
                status_code=409,
                code="recipe_in_use",
            )
            assert (
                client.delete(f"/api/meal-plans/{plan_b}", headers=owner_headers).status_code == 204
            )
            assert client.delete(f"/api/recipes/{r2}", headers=owner_headers).status_code == 204


@pytest.mark.parametrize("constraint_name", ["fk_some_other_constraint", None])
def test_delete_recipe_other_integrity_error_is_not_recipe_in_use(
    db_engine: Engine,
    constraint_name: str | None,
) -> None:
    """PLAN-17: only fk_meal_plan_entries_recipe_id_recipes maps to recipe_in_use."""

    class _FakeDiag:
        def __init__(self, name: str | None) -> None:
            self.constraint_name = name

    class _FakeOrig(Exception):
        def __init__(self, name: str | None) -> None:
            super().__init__("integrity failure")
            self.diag = _FakeDiag(name)

    fake_exc = IntegrityError("DELETE ...", {}, _FakeOrig(constraint_name))
    session = create_session_factory(db_engine)()
    try:
        with (
            patch("app.domain.recipes.delete_recipe_by_id", side_effect=fake_exc),
            pytest.raises(IntegrityError),
        ):
            domain_delete_recipe(session, user_id=uuid.uuid4(), recipe_id=uuid.uuid4())
    finally:
        session.close()


def test_get_meal_plan_concurrent_delete_after_read_never_500(
    db_engine: Engine,
    test_database_url: URL,
) -> None:
    """PLAN-13: deleting a meal plan after the first SELECT never yields 500."""
    key = _TestKey()
    user_id = uuid.uuid4()
    scrambled = [
        (day, meal) for day in range(7, 0, -1) for meal in ("dinner", "breakfast", "lunch")
    ]
    plan_id, _ = _insert_raw_plan(
        db_engine,
        user_id=user_id,
        title="Race Plan",
        entry_insert_order=scrambled,
    )
    fired = False

    def _delete_after_first_select(
        _conn: Any,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: Any,
    ) -> None:
        nonlocal fired
        stmt_lower = statement.lower()
        if (
            fired
            or not stmt_lower.lstrip().startswith("select")
            or "app.meal_plans" not in stmt_lower
        ):
            return
        fired = True
        other_engine = create_db_engine(database_url=test_database_url)
        try:
            with other_engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM app.meal_plans WHERE id = :id"),
                    {"id": plan_id},
                )
        finally:
            other_engine.dispose()

    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url),
            db_engine=db_engine,
        )
        event.listen(db_engine, "after_cursor_execute", _delete_after_first_select)
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                resp = client.get(
                    f"/api/meal-plans/{plan_id}",
                    headers=key.bearer_header(user_id),
                )
        finally:
            event.remove(db_engine, "after_cursor_execute", _delete_after_first_select)

    assert fired is True
    assert resp.status_code in (200, 404)
    if resp.status_code == 200:
        plan = resp.json()
        assert plan["id"] == str(plan_id)
        slots = [(entry["day"], entry["meal"]) for entry in plan["entries"]]
        assert slots == _expected_slot_order()
