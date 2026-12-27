import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.engine import URL

from app.ai.interface import RecipeGenerator
from app.ai.sample import SampleRecipeGenerator
from app.api.settings import ApiSettings
from app.bff.main import create_app as create_bff_app
from app.bff.sessions import session_key
from app.db.session import DatabaseRuntime
from app.db.settings import DatabaseSettings
from app.domain.jobs import execute_meal_plan_job
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from tests.bff_contract_check import (
    assert_matches_schema,
    get_response_schema,
    load_bff_contract,
)
from tests.bff_helpers import (
    INTERNAL_HEADERS,
    assert_no_internal_headers,
    cookie_headers,
    core_api_bridge,
    make_bff_settings,
    mutate_session,
    read_session,
    register_session,
    stub_core_api,
)


class _RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[uuid.UUID] = []

    def enqueue(self, job_id: uuid.UUID) -> None:
        self.enqueued.append(job_id)

    def close(self) -> None:
        return


@pytest.fixture()
def redis_cleanup(test_redis_url: str) -> Iterator[tuple[redis.Redis, list[str]]]:
    client: redis.Redis = redis.Redis.from_url(
        test_redis_url,
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        retry_on_timeout=False,
    )
    tokens: list[str] = []
    try:
        yield client, tokens
    finally:
        keys = [session_key(token) for token in tokens if token]
        if keys:
            client.delete(*keys)
        client.close()


def _sample_gen_factory(_settings: ApiSettings) -> RecipeGenerator:
    return SampleRecipeGenerator(plan_delay_seconds=0.0)


def test_ac_plan_10_signed_in_seven_operations_match_contract_end_to_end(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-PLAN-10, PLAN-18..20: all seven signed-in BFF meal plan operations match contract."""
    _raw_redis, tokens = redis_cleanup
    contract = load_bff_contract()
    queue = _RecordingQueue()
    db_runtime = DatabaseRuntime(DatabaseSettings(url=test_database_url), engine=db_engine)

    with core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
        recipe_generator_factory=_sample_gen_factory,
        job_queue=queue,
    ) as core_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens, prefix="meal-plans")
            headers = cookie_headers(token)

            # 1. Start first job -> 202.
            gen_res = client.post(
                "/bff/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["tomato", "pasta"], "dietary_preferences": ["vegetarian"]},
            )
            assert gen_res.status_code == 202, gen_res.text
            job_body = gen_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/meal-plans/generate", "post", 202),
                job_body,
            )
            job_id = uuid.UUID(job_body["id"])

            # Duplicate generate while active -> 409 job_in_progress.
            dup_res = client.post(
                "/bff/meal-plans/generate",
                headers=headers,
                json={"dietary_preferences": ["vegan"]},
            )
            assert dup_res.status_code == 409, dup_res.text
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/meal-plans/generate", "post", 409),
                dup_res.json(),
            )
            assert dup_res.json()["code"] == "job_in_progress"

            # 2. Get job while queued -> 200.
            job_res = client.get(f"/bff/jobs/{job_id}", headers=headers)
            assert job_res.status_code == 200, job_res.text
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/jobs/{job_id}", "get", 200),
                job_res.json(),
            )
            assert job_res.json()["status"] == "queued"

            # Run the job synchronously via plain Python runner.
            execute_meal_plan_job(
                job_id,
                db_runtime=db_runtime,
                recipe_generator=SampleRecipeGenerator(plan_delay_seconds=0.0),
            )
            done_res = client.get(f"/bff/jobs/{job_id}", headers=headers)
            assert done_res.status_code == 200, done_res.text
            done_body = done_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/jobs/{job_id}", "get", 200),
                done_body,
            )
            assert done_body["status"] == "succeeded"
            plan_id = done_body["meal_plan_id"]
            assert isinstance(plan_id, str)

            # Start a second job so the page response includes both saved plans and active_job.
            second_res = client.post(
                "/bff/meal-plans/generate",
                headers=headers,
                json={"dietary_preferences": ["vegan"]},
            )
            assert second_res.status_code == 202, second_res.text
            second_job_id = second_res.json()["id"]

            # 3. Get meal plans page -> 200 with saved plan AND active job (AC-PLAN-10).
            page_res = client.get(
                "/bff/meal-plans",
                headers=headers,
                params={"page": 1, "page_size": 10},
            )
            assert page_res.status_code == 200, page_res.text
            page_body = page_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/meal-plans", "get", 200),
                page_body,
            )
            assert page_body["plans"]["total"] == 1
            assert page_body["plans"]["items"][0]["id"] == plan_id
            assert page_body["active_job"]["id"] == second_job_id

            # 4. Get meal plan week -> 200 with 7 ordered days and 3 meals each (AC-PLAN-10).
            week_res = client.get(f"/bff/meal-plans/{plan_id}", headers=headers)
            assert week_res.status_code == 200, week_res.text
            week_body = week_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/meal-plans/{plan_id}", "get", 200),
                week_body,
            )
            assert [day["day"] for day in week_body["days"]] == [1, 2, 3, 4, 5, 6, 7]
            first_entry_id = week_body["days"][0]["breakfast"]["entry_id"]

            # 5. Create entry recipe -> 200 Recipe, links meal, blocks recipe delete with 409.
            entry_recipe_res = client.post(
                f"/bff/meal-plans/{plan_id}/entries/{first_entry_id}/recipe",
                headers=headers,
            )
            assert entry_recipe_res.status_code == 200, entry_recipe_res.text
            recipe_body = entry_recipe_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(
                    contract, "/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe", "post", 200
                ),
                recipe_body,
            )
            recipe_id = recipe_body["id"]

            linked_week = client.get(f"/bff/meal-plans/{plan_id}", headers=headers).json()
            assert linked_week["days"][0]["breakfast"]["recipe_id"] == recipe_id
            assert client.delete(f"/bff/recipes/{recipe_id}", headers=headers).status_code == 409

            # 6. Unlink entry recipe -> 204 empty body.
            unlink_res = client.delete(
                f"/bff/meal-plans/{plan_id}/entries/{first_entry_id}/recipe",
                headers=headers,
            )
            assert unlink_res.status_code == 204, unlink_res.text
            assert unlink_res.content == b""
            unlinked_week = client.get(f"/bff/meal-plans/{plan_id}", headers=headers).json()
            assert unlinked_week["days"][0]["breakfast"]["recipe_id"] is None

            # 7. Delete meal plan -> 204 empty body; re-reading returns 404.
            del_res = client.delete(f"/bff/meal-plans/{plan_id}", headers=headers)
            assert del_res.status_code == 204, del_res.text
            assert del_res.content == b""
            missing_res = client.get(f"/bff/meal-plans/{plan_id}", headers=headers)
            assert missing_res.status_code == 404
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/meal-plans/{plan_id}", "get", 404),
                missing_res.json(),
            )


def test_plan_18_page_job_finishing_between_reads_never_hides_both(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """PLAN-18: if an active job finishes between the two reads, the response keeps both."""
    _raw_redis, tokens = redis_cleanup
    contract = load_bff_contract()
    job_id = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    job_obj = {
        "id": job_id,
        "status": "running",
        "meal_plan_id": None,
        "error": None,
        "created_at": "2026-01-01T12:00:00Z",
    }
    plan_summary = {
        "id": plan_id,
        "title": "Week Plan",
        "dietary_preferences": ["vegan"],
        "servings": 2,
        "created_at": "2026-01-01T12:00:05Z",
    }
    state = {"finished": False}

    def handler(
        _m: str, req_path: str, _b: bytes, _auth: str | None
    ) -> tuple[int, bytes, dict[str, str]]:
        path_only = req_path.split("?", 1)[0]
        if path_only == "/api/jobs/active":
            job_payload = {"job": None if state["finished"] else job_obj}
            state["finished"] = True
            return (200, json.dumps(job_payload).encode("utf-8"), dict(INTERNAL_HEADERS))
        if path_only == "/api/meal-plans":
            plans = [plan_summary] if state["finished"] else []
            state["finished"] = True
            plans_payload = {"items": plans, "page": 1, "page_size": 20, "total": len(plans)}
            return (200, json.dumps(plans_payload).encode("utf-8"), dict(INTERNAL_HEADERS))
        return (404, b'{"code":"not_found","message":"Not found.","fields":[]}', {})

    with stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            stub_api.reset_requests()

            res = client.get("/bff/meal-plans", headers=cookie_headers(token))

    assert res.status_code == 200, res.text
    body = res.json()
    assert_matches_schema(
        contract,
        get_response_schema(contract, "/bff/meal-plans", "get", 200),
        body,
    )
    assert [r[1].split("?", 1)[0] for r in stub_api.requests] == [
        "/api/jobs/active",
        "/api/meal-plans",
    ]
    assert body["active_job"] is not None
    assert body["active_job"]["id"] == job_id
    assert body["plans"]["total"] == 1
    assert body["plans"]["items"][0]["id"] == plan_id


def test_plan_18_page_returns_failure_when_either_upstream_request_fails(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """PLAN-18: if either /api/jobs/active or /api/meal-plans fails, return that failure."""
    _raw_redis, tokens = redis_cleanup
    err_body = {"code": "service_unavailable", "message": SERVICE_UNAVAILABLE_MESSAGE, "fields": []}
    mode = {"fail": "job"}

    def handler(
        _m: str, req_path: str, _b: bytes, _auth: str | None
    ) -> tuple[int, bytes, dict[str, str]]:
        path_only = req_path.split("?", 1)[0]
        if path_only == "/api/jobs/active" and mode["fail"] == "job":
            return (503, json.dumps(err_body).encode("utf-8"), dict(INTERNAL_HEADERS))
        if path_only == "/api/jobs/active":
            return (200, json.dumps({"job": None}).encode("utf-8"), dict(INTERNAL_HEADERS))
        return (503, json.dumps(err_body).encode("utf-8"), dict(INTERNAL_HEADERS))

    with stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            stub_api.reset_requests()

            res_job_fail = client.get("/bff/meal-plans", headers=cookie_headers(token))
            assert res_job_fail.status_code == 503
            assert res_job_fail.json() == err_body
            assert_no_internal_headers(res_job_fail.headers)
            assert [r[1].split("?", 1)[0] for r in stub_api.requests] == ["/api/jobs/active"]

            mode["fail"] = "plans"
            stub_api.reset_requests()
            res_plans_fail = client.get("/bff/meal-plans", headers=cookie_headers(token))
            assert res_plans_fail.status_code == 503
            assert res_plans_fail.json() == err_body
            assert_no_internal_headers(res_plans_fail.headers)
            assert [r[1].split("?", 1)[0] for r in stub_api.requests] == [
                "/api/jobs/active",
                "/api/meal-plans",
            ]


@pytest.mark.parametrize(
    ("method", "path", "json_body", "status", "payload"),
    [
        (
            "POST",
            "/bff/meal-plans/generate",
            {"ingredients": ["tomato"]},
            409,
            {"code": "job_in_progress", "message": "Already running.", "fields": []},
        ),
        (
            "POST",
            "/bff/meal-plans/generate",
            {"ingredients": ["tomato"]},
            422,
            {
                "code": "validation_error",
                "message": "Invalid input.",
                "fields": [{"field": "ingredients", "message": "Bad value."}],
            },
        ),
        (
            "POST",
            "/bff/meal-plans/generate",
            {"ingredients": ["tomato"]},
            503,
            {"code": "service_unavailable", "message": SERVICE_UNAVAILABLE_MESSAGE, "fields": []},
        ),
        (
            "GET",
            f"/bff/jobs/{uuid.uuid4()}",
            None,
            404,
            {"code": "not_found", "message": "Job not found.", "fields": []},
        ),
        (
            "GET",
            f"/bff/meal-plans/{uuid.uuid4()}",
            None,
            404,
            {"code": "not_found", "message": "Meal plan not found.", "fields": []},
        ),
        (
            "DELETE",
            f"/bff/meal-plans/{uuid.uuid4()}",
            None,
            404,
            {"code": "not_found", "message": "Meal plan not found.", "fields": []},
        ),
        (
            "POST",
            f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
            None,
            404,
            {"code": "not_found", "message": "Entry not found.", "fields": []},
        ),
        (
            "POST",
            f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
            None,
            502,
            {"code": "ai_invalid_response", "message": "Unusable answer.", "fields": []},
        ),
        (
            "POST",
            f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
            None,
            503,
            {"code": "ai_unavailable", "message": "AI down.", "fields": []},
        ),
        (
            "POST",
            f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
            None,
            504,
            {"code": "ai_timeout", "message": "Timed out.", "fields": []},
        ),
        (
            "DELETE",
            f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
            None,
            404,
            {"code": "not_found", "message": "Entry not found.", "fields": []},
        ),
    ],
)
def test_plan_20_passes_through_errors_matching_contract_and_strips_headers(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    status: int,
    payload: dict[str, Any],
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """PLAN-20, GEN-13: error statuses/bodies pass through unchanged without internal headers."""
    _raw_redis, tokens = redis_cleanup
    contract = load_bff_contract()

    def handler(_m: str, _p: str, _b: bytes, _a: str | None) -> tuple[int, bytes, dict[str, str]]:
        return (status, json.dumps(payload).encode("utf-8"), dict(INTERNAL_HEADERS))

    with stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            res = client.request(method, path, headers=cookie_headers(token), json=json_body)

    assert res.status_code == status, res.text
    assert res.json() == payload
    assert_no_internal_headers(res.headers)
    assert_matches_schema(contract, contract["components"]["schemas"]["Error"], res.json())


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/bff/meal-plans/generate", {"ingredients": ["tomato"]}),
        ("DELETE", f"/bff/meal-plans/{uuid.uuid4()}", None),
        ("POST", f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe", None),
        ("DELETE", f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe", None),
    ],
)
def test_bff_11_origin_check_blocks_cross_site_meal_plan_mutations(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: cross-site Origin gets 403 origin_mismatch without calling core API."""
    _raw_redis, tokens = redis_cleanup

    def ok_core(_m: str, _p: str, _b: bytes, _a: str | None) -> tuple[int, bytes, dict[str, str]]:
        return (204, b"", {})

    with stub_core_api(ok_core) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            stub_api.reset_requests()
            res = client.request(
                method,
                path,
                headers={**cookie_headers(token), "Origin": "http://evil.example"},
                json=json_body,
            )

    assert res.status_code == 403
    assert res.json()["code"] == "origin_mismatch"
    assert stub_api.requests == []


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/bff/meal-plans/generate", {"ingredients": ["tomato"]}),
        ("GET", f"/bff/jobs/{uuid.uuid4()}", None),
        ("GET", "/bff/meal-plans", None),
        ("GET", f"/bff/meal-plans/{uuid.uuid4()}", None),
        ("DELETE", f"/bff/meal-plans/{uuid.uuid4()}", None),
        ("POST", f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe", None),
        ("DELETE", f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe", None),
    ],
)
def test_gen_03_meal_plan_endpoints_require_session(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """GEN-03: all seven meal plan BFF endpoints return 401 without a session cookie."""

    def fail_if_called(
        _m: str, _p: str, _b: bytes, _a: str | None
    ) -> tuple[int, bytes, dict[str, str]]:
        return (500, b"{}", {})

    with stub_core_api(fail_if_called) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            res = client.request(method, path, json=json_body)
    assert res.status_code == 401
    assert res.json()["code"] == "not_authenticated"
    assert stub_api.requests == []


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/bff/meal-plans/generate", {"ingredients": [], "dietary_preferences": []}),
        ("GET", "/bff/jobs/not-a-uuid", None),
        ("GET", "/bff/meal-plans?page=0", None),
        ("GET", "/bff/meal-plans/not-a-uuid", None),
        ("DELETE", "/bff/meal-plans/not-a-uuid", None),
        ("POST", "/bff/meal-plans/not-a-uuid/entries/not-a-uuid/recipe", None),
        ("DELETE", f"/bff/meal-plans/{uuid.uuid4()}/entries/not-a-uuid/recipe", None),
    ],
)
def test_plan_20_shared_validation_returns_422_without_calling_core_api(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """PLAN-20: invalid bodies, queries, and UUID params return 422 before calling core API."""
    _raw_redis, tokens = redis_cleanup

    def fail_if_called(
        _m: str, _p: str, _b: bytes, _a: str | None
    ) -> tuple[int, bytes, dict[str, str]]:
        return (500, b"{}", {})

    with stub_core_api(fail_if_called) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            stub_api.reset_requests()
            res = client.request(method, path, headers=cookie_headers(token), json=json_body)
    assert res.status_code == 422
    assert res.json()["code"] == "validation_error"
    assert stub_api.requests == []


def test_bff_08_renewal_on_meal_plans_page(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: proactive and reactive token renewal succeed silently on GET /bff/meal-plans."""
    raw_redis, tokens = redis_cleanup
    with core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
        job_queue=_RecordingQueue(),
    ) as core_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=core_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            headers = cookie_headers(token)
            initial = read_session(raw_redis, token)
            assert initial is not None

            mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(seconds=10))
            assert client.get("/bff/meal-plans", headers=headers).status_code == 200
            after_proactive = read_session(raw_redis, token)
            assert after_proactive is not None
            assert after_proactive.access_token != initial.access_token

            mutate_session(
                raw_redis,
                token,
                access_token="stale-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            assert client.get("/bff/meal-plans", headers=headers).status_code == 200
            after_reactive = read_session(raw_redis, token)
            assert after_reactive is not None
            assert after_reactive.access_token != "stale-token"


def test_plan_20_strips_internal_headers_on_200_202_and_204(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """PLAN-20, GEN-13: success 200/202/204 responses strip internal upstream headers."""
    _raw_redis, tokens = redis_cleanup
    plan_id = str(uuid.uuid4())
    entry_id = str(uuid.uuid4())
    job_obj = {
        "id": str(uuid.uuid4()),
        "status": "queued",
        "meal_plan_id": None,
        "error": None,
        "created_at": "2026-01-01T12:00:00Z",
    }

    def handler(
        method: str,
        req_path: str,
        _b: bytes,
        _a: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        if method == "POST" and req_path == "/api/meal-plans/generate":
            return (202, json.dumps(job_obj).encode("utf-8"), dict(INTERNAL_HEADERS))
        if method == "GET" and req_path.startswith("/api/jobs/"):
            return (200, json.dumps(job_obj).encode("utf-8"), dict(INTERNAL_HEADERS))
        if method == "DELETE":
            return (204, b"", dict(INTERNAL_HEADERS))
        return (404, b'{"code":"not_found","message":"Not found.","fields":[]}', {})

    with stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=stub_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            headers = cookie_headers(token)

            gen_res = client.post(
                "/bff/meal-plans/generate", headers=headers, json={"ingredients": ["tomato"]}
            )
            assert gen_res.status_code == 202
            assert gen_res.json() == job_obj
            assert_no_internal_headers(gen_res.headers)

            job_res = client.get(f"/bff/jobs/{job_obj['id']}", headers=headers)
            assert job_res.status_code == 200
            assert job_res.json() == job_obj
            assert_no_internal_headers(job_res.headers)

            unlink_res = client.delete(
                f"/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe", headers=headers
            )
            assert unlink_res.status_code == 204
            assert unlink_res.content == b""
            assert_no_internal_headers(unlink_res.headers)

            del_res = client.delete(f"/bff/meal-plans/{plan_id}", headers=headers)
            assert del_res.status_code == 204
            assert del_res.content == b""
            assert_no_internal_headers(del_res.headers)
