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

from app.bff.main import create_app as create_bff_app
from app.bff.sessions import session_key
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
from tests.helpers import get_closed_local_port

_SAMPLE_RECIPE: dict[str, Any] = {
    "title": "Tomato Basil Pasta",
    "instructions": "Boil pasta.\nToss with tomato and basil.",
    "ingredients": [
        {"name": "Tomato", "quantity": "2"},
        {"name": "basil", "quantity": "1 handful"},
    ],
    "dietary_tags": ["vegan"],
    "servings": 2,
    "total_minutes": 20,
}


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


def test_stat_04_signed_in_ratings_and_stats_match_contract_end_to_end(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """STAT-04, AC-RATE-01..04, AC-STAT-01..02: signed-in BFF ratings & stats match contract."""
    _raw_redis, tokens = redis_cleanup
    contract = load_bff_contract()

    with core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
    ) as core_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=core_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token_a, _user_a = register_session(client, tokens, prefix="stats-a")
            headers_a = cookie_headers(token_a)
            # Clear cookies so registering user B does not replace user A's session.
            client.cookies.clear()
            token_b, _user_b = register_session(client, tokens, prefix="stats-b")
            client.cookies.clear()
            headers_b = cookie_headers(token_b)

            # New user stats are empty and average_rating is null.
            empty_stats_res = client.get("/bff/stats", headers=headers_a)
            assert empty_stats_res.status_code == 200, empty_stats_res.text
            empty_stats = empty_stats_res.json()
            assert_matches_schema(
                contract, get_response_schema(contract, "/bff/stats", "get", 200), empty_stats
            )
            assert empty_stats == {
                "total_recipes": 0,
                "total_meal_plans": 0,
                "recipes_last_7_days": 0,
                "top_ingredients": [],
                "by_diet": [],
                "average_rating": None,
                "highest_rated": [],
            }

            # Save a recipe and rate it twice.
            save_res = client.post("/bff/recipes", headers=headers_a, json=_SAMPLE_RECIPE)
            assert save_res.status_code == 201, save_res.text
            recipe_id = save_res.json()["id"]

            r1_res = client.put(
                f"/bff/recipes/{recipe_id}/rating",
                headers=headers_a,
                json={"stars": 3, "comment": "Good start"},
            )
            assert r1_res.status_code == 200, r1_res.text
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/recipes/{recipe_id}/rating", "put", 200),
                r1_res.json(),
            )

            r2_res = client.put(
                f"/bff/recipes/{recipe_id}/rating",
                headers=headers_a,
                json={"stars": 4, "comment": "Even better"},
            )
            assert r2_res.status_code == 200, r2_res.text
            rating = r2_res.json()
            assert_matches_schema(
                contract,
                get_response_schema(contract, "/bff/recipes/{recipe_id}/rating", "put", 200),
                rating,
            )
            assert rating["stars"] == 4
            assert rating["comment"] == "Even better"

            # Recipe detail and list expose the updated rating.
            detail_res = client.get(f"/bff/recipes/{recipe_id}", headers=headers_a)
            assert detail_res.status_code == 200
            assert detail_res.json()["rating"] == rating
            list_res = client.get("/bff/recipes", headers=headers_a)
            assert list_res.status_code == 200
            assert list_res.json()["items"][0]["rating"] == rating

            # Stats reflect the rated recipe.
            stats_res = client.get("/bff/stats", headers=headers_a)
            assert stats_res.status_code == 200, stats_res.text
            stats = stats_res.json()
            assert_matches_schema(
                contract, get_response_schema(contract, "/bff/stats", "get", 200), stats
            )
            assert stats["total_recipes"] == 1
            assert stats["recipes_last_7_days"] == 1
            assert stats["average_rating"] == 4.0
            assert stats["top_ingredients"] == [
                {"name": "basil", "count": 1},
                {"name": "tomato", "count": 1},
            ]
            assert stats["by_diet"] == [{"name": "vegan", "count": 1}]
            assert stats["highest_rated"] == [
                {"id": recipe_id, "title": _SAMPLE_RECIPE["title"], "stars": 4}
            ]

            # Another user cannot rate or delete the first user's recipe rating.
            other_put = client.put(
                f"/bff/recipes/{recipe_id}/rating", headers=headers_b, json={"stars": 1}
            )
            other_del = client.delete(f"/bff/recipes/{recipe_id}/rating", headers=headers_b)
            for res in (other_put, other_del):
                assert res.status_code == 404
                assert_matches_schema(
                    contract, contract["components"]["schemas"]["Error"], res.json()
                )
                assert res.json()["code"] == "not_found"

            # Deleting twice returns 204 both times and clears stats rating.
            for _ in range(2):
                del_res = client.delete(f"/bff/recipes/{recipe_id}/rating", headers=headers_a)
                assert del_res.status_code == 204
                assert del_res.content == b""

            after_stats = client.get("/bff/stats", headers=headers_a).json()
            assert after_stats["average_rating"] is None
            assert after_stats["highest_rated"] == []


@pytest.mark.parametrize(
    ("method", "path", "json_body", "status", "payload"),
    [
        (
            "PUT",
            f"/bff/recipes/{uuid.uuid4()}/rating",
            {"stars": 4},
            404,
            {"code": "not_found", "message": "Recipe not found.", "fields": []},
        ),
        (
            "PUT",
            f"/bff/recipes/{uuid.uuid4()}/rating",
            {"stars": 4},
            422,
            {
                "code": "validation_error",
                "message": "Invalid input.",
                "fields": [{"field": "comment", "message": "Too long."}],
            },
        ),
        (
            "PUT",
            f"/bff/recipes/{uuid.uuid4()}/rating",
            {"stars": 4},
            503,
            {"code": "service_unavailable", "message": SERVICE_UNAVAILABLE_MESSAGE, "fields": []},
        ),
        (
            "DELETE",
            f"/bff/recipes/{uuid.uuid4()}/rating",
            None,
            404,
            {"code": "not_found", "message": "Recipe not found.", "fields": []},
        ),
        (
            "DELETE",
            f"/bff/recipes/{uuid.uuid4()}/rating",
            None,
            503,
            {"code": "service_unavailable", "message": SERVICE_UNAVAILABLE_MESSAGE, "fields": []},
        ),
        (
            "GET",
            "/bff/stats",
            None,
            503,
            {"code": "service_unavailable", "message": SERVICE_UNAVAILABLE_MESSAGE, "fields": []},
        ),
    ],
)
def test_stat_04_passes_through_errors_matching_contract_and_strips_headers(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    status: int,
    payload: dict[str, Any],
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """STAT-04, GEN-13: 404/422/503 pass through unchanged without internal upstream headers."""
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


def test_stat_04_strips_internal_headers_on_200_and_204(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """STAT-04: success responses strip internal upstream headers."""
    _raw_redis, tokens = redis_cleanup
    recipe_id = str(uuid.uuid4())
    rating_obj = {"stars": 5, "comment": "Great", "updated_at": "2026-01-01T12:00:00Z"}
    stats_obj = {
        "total_recipes": 1,
        "total_meal_plans": 0,
        "recipes_last_7_days": 1,
        "top_ingredients": [],
        "by_diet": [],
        "average_rating": 5.0,
        "highest_rated": [{"id": recipe_id, "title": "Soup", "stars": 5}],
    }

    def handler(
        method: str, req_path: str, _b: bytes, _a: str | None
    ) -> tuple[int, bytes, dict[str, str]]:
        if method == "PUT" and req_path == f"/api/recipes/{recipe_id}/rating":
            return (200, json.dumps(rating_obj).encode("utf-8"), dict(INTERNAL_HEADERS))
        if method == "DELETE" and req_path == f"/api/recipes/{recipe_id}/rating":
            return (204, b"", dict(INTERNAL_HEADERS))
        if method == "GET" and req_path == "/api/stats":
            return (200, json.dumps(stats_obj).encode("utf-8"), dict(INTERNAL_HEADERS))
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
            put_res = client.put(
                f"/bff/recipes/{recipe_id}/rating", headers=headers, json={"stars": 5}
            )
            assert put_res.status_code == 200 and put_res.json() == rating_obj
            assert_no_internal_headers(put_res.headers)

            del_res = client.delete(f"/bff/recipes/{recipe_id}/rating", headers=headers)
            assert del_res.status_code == 204 and del_res.content == b""
            assert_no_internal_headers(del_res.headers)

            stats_res = client.get("/bff/stats", headers=headers)
            assert stats_res.status_code == 200 and stats_res.json() == stats_obj
            assert_no_internal_headers(stats_res.headers)


def test_stat_04_unreachable_core_api_returns_503(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """GEN-13, STAT-04: unreachable core API yields 503 service_unavailable."""
    _raw_redis, tokens = redis_cleanup
    closed_port = get_closed_local_port()
    app = create_bff_app(
        settings=make_bff_settings(
            redis_url=test_redis_url,
            api_url=f"http://127.0.0.1:{closed_port}",
            auth_url=test_auth_url,
        )
    )
    with TestClient(app) as client:
        token, _user = register_session(client, tokens)
        headers = cookie_headers(token)
        for method, path, body in (
            ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 4}),
            ("DELETE", f"/bff/recipes/{uuid.uuid4()}/rating", None),
            ("GET", "/bff/stats", None),
        ):
            res = client.request(method, path, headers=headers, json=body)
            assert res.status_code == 503
            assert res.json() == {
                "code": "service_unavailable",
                "message": SERVICE_UNAVAILABLE_MESSAGE,
                "fields": [],
            }


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 4}),
        ("DELETE", f"/bff/recipes/{uuid.uuid4()}/rating", None),
        ("GET", "/bff/stats", None),
    ],
)
def test_gen_03_ratings_and_stats_require_session(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """GEN-03: all three operations require a session cookie."""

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
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 4}),
        ("DELETE", f"/bff/recipes/{uuid.uuid4()}/rating", None),
    ],
)
def test_bff_11_origin_check_blocks_cross_site_rating_mutations(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: cross-site Origin gets 403 origin_mismatch without calling core API."""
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
        ("PUT", "/bff/recipes/not-a-uuid/rating", {"stars": 4}),
        ("DELETE", "/bff/recipes/not-a-uuid/rating", None),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 0}),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 6}),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": "4"}),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {}),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 4, "comment": "a" * 1001}),
        ("PUT", f"/bff/recipes/{uuid.uuid4()}/rating", {"stars": 4, "comment": "bad\x00text"}),
    ],
)
def test_stat_04_validation_returns_422_without_calling_core_api(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """STAT-04, AC-RATE-02: invalid inputs return 422 before calling the core API."""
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
            res = client.request(method, path, headers=cookie_headers(token), json=json_body)
    assert res.status_code == 422
    assert res.json()["code"] == "validation_error"
    assert stub_api.requests == []


def test_bff_08_renewal_on_stats_and_rating(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: proactive and reactive renewal succeed silently on stats and rating endpoints."""
    raw_redis, tokens = redis_cleanup
    with core_api_bridge(
        database_url=test_database_url, auth_url=test_auth_url, db_engine=db_engine
    ) as core_api:
        app = create_bff_app(
            settings=make_bff_settings(
                redis_url=test_redis_url, api_url=core_api.url, auth_url=test_auth_url
            )
        )
        with TestClient(app) as client:
            token, _user = register_session(client, tokens)
            headers = cookie_headers(token)
            recipe_id = client.post("/bff/recipes", headers=headers, json=_SAMPLE_RECIPE).json()[
                "id"
            ]
            initial = read_session(raw_redis, token)
            assert initial is not None

            mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(seconds=10))
            assert client.get("/bff/stats", headers=headers).status_code == 200
            after_proactive = read_session(raw_redis, token)
            assert after_proactive is not None
            assert after_proactive.access_token != initial.access_token

            mutate_session(
                raw_redis,
                token,
                access_token="stale-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            assert (
                client.put(
                    f"/bff/recipes/{recipe_id}/rating", headers=headers, json={"stars": 5}
                ).status_code
                == 200
            )
            after_reactive = read_session(raw_redis, token)
            assert after_reactive is not None
            assert after_reactive.access_token != "stale-token"
