import json
import logging
import socket
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from typing import Any

import jwt
import pytest
import redis
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL

from app.ai.interface import (
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
    GeneratedMealPlan,
    MealRecipeRequest,
)
from app.ai.sample import SampleRecipeGenerator
from app.api.daily_limit import (
    DAILY_LIMIT_KEY_PREFIX,
    DailyLimitStore,
    daily_limit_key,
)
from app.api.main import create_app
from app.api.recipe_cache import RECIPE_CACHE_KEY_PREFIX, build_recipe_cache_key
from app.api.settings import (
    DEFAULT_DAILY_GENERATION_LIMIT,
    DEFAULT_DEMO_DAILY_GENERATION_LIMIT,
    ApiSettings,
    get_api_settings,
)
from app.bff.main import create_app as create_bff_app
from app.bff.sessions import session_key
from app.db.settings import DatabaseSettings
from app.shared.recipe_search import SourceRecipe
from app.shared.schemas import (
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    RecipeContent,
)
from tests.bff_contract_check import (
    assert_matches_schema,
    get_response_schema,
    load_bff_contract,
)
from tests.bff_helpers import (
    INTERNAL_HEADERS,
    assert_no_internal_headers,
    cookie_headers,
    make_bff_settings,
    register_session,
    stub_core_api,
)
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims


class _TestKey:
    def __init__(self, kid: str = "save-key-1") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(
        self,
        user_id: uuid.UUID,
        *,
        email: str = "chef@example.com",
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        token = jwt.encode(
            valid_claims(sub=str(user_id), email=email),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        headers = {"Authorization": f"Bearer {token}"}
        if extra_headers:
            headers.update(extra_headers)
        return headers


class _RecordingQueue:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.enqueued: list[uuid.UUID] = []
        self._error = error

    def enqueue(self, job_id: uuid.UUID) -> None:
        if self._error is not None:
            raise self._error
        self.enqueued.append(job_id)

    def close(self) -> None:
        return


class _FakeGenerator:
    def __init__(self, *, error: BaseException | None = None) -> None:
        self._lock = threading.Lock()
        self.recipe_calls: list[GenerateRecipesRequest | MealRecipeRequest] = []
        self.plan_calls: list[GenerateMealPlanRequest] = []
        self._error = error
        self._batch = 0

    def set_error(self, error: BaseException | None) -> None:
        with self._lock:
            self._error = error

    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Sequence[SourceRecipe] = (),
    ) -> list[RecipeContent]:
        _ = inspiration
        with self._lock:
            self.recipe_calls.append(request)
            self._batch += 1
            batch = self._batch
            error = self._error
        if error is not None:
            raise error
        tags = list(request.dietary_preferences)
        return [
            RecipeContent(
                title=f"Generated Batch {batch} Recipe {idx + 1}",
                instructions="Mix ingredients.\nCook until done.",
                ingredients=[Ingredient(name="tomato", quantity="2")],
                dietary_tags=tags,
                servings=request.servings,
                total_minutes=15,
            )
            for idx in range(request.count)
        ]

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        with self._lock:
            self.plan_calls.append(request)
            error = self._error
        if error is not None:
            raise error
        return await SampleRecipeGenerator(plan_delay_seconds=0.0).generate_meal_plan(request)


def _make_settings(
    auth_url: str,
    database_url: URL,
    *,
    redis_url: str,
    gemini_api_key: str = "fake-gemini-key",
    gemini_model: str = "test-model-v1",
    daily_generation_limit: int = 40,
    demo_daily_generation_limit: int = 20,
    redis_guard_timeout_seconds: float = 0.5,
) -> ApiSettings:
    return ApiSettings(
        database=DatabaseSettings(url=database_url),
        gemini_api_key=gemini_api_key,
        gemini_model=gemini_model,
        auth_url=auth_url,
        redis_url=redis_url,
        daily_generation_limit=daily_generation_limit,
        demo_daily_generation_limit=demo_daily_generation_limit,
        redis_connect_timeout_seconds=redis_guard_timeout_seconds,
        redis_socket_timeout_seconds=redis_guard_timeout_seconds,
        redis_guard_timeout_seconds=redis_guard_timeout_seconds,
    )


def _assert_error(response: Any, *, status_code: int, code: str) -> dict[str, Any]:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    assert isinstance(body["message"], str) and body["message"].strip() != ""
    assert isinstance(body["fields"], list)
    return body


@contextmanager
def _clean_redis(redis_url: str) -> Iterator[redis.Redis]:
    client: redis.Redis = redis.Redis.from_url(redis_url, decode_responses=True)
    try:
        client.flushdb()
        yield client
    finally:
        client.flushdb()
        client.close()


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


def _seed_meal_plan_with_entry(
    db_engine: Engine,
    *,
    user_id: uuid.UUID,
    linked_recipe_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    plan_id = uuid.uuid4()
    entry_id = uuid.uuid4()
    with db_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO app.meal_plans (
                    id, user_id, title, dietary_preferences, servings, created_at
                )
                VALUES (:id, :user_id, :title, :prefs, :servings, NOW())
                """
            ),
            {
                "id": plan_id,
                "user_id": user_id,
                "title": "Test Week",
                "prefs": ["vegetarian"],
                "servings": 2,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO app.meal_plan_entries (
                    id, meal_plan_id, day, meal, title, description, recipe_id
                )
                VALUES (:id, :plan_id, 1, 'breakfast', 'Berry Oats', 'Warm oats.', :recipe_id)
                """
            ),
            {
                "id": entry_id,
                "plan_id": plan_id,
                "recipe_id": linked_recipe_id,
            },
        )
    return plan_id, entry_id


# ---------------------------------------------------------------------------
# Settings validation (SAVE-03)
# ---------------------------------------------------------------------------


def test_save_03_daily_limit_settings_defaults_and_parsing() -> None:
    """SAVE-03: defaults are 40 and 20; unset/blank use defaults; positive ints parse."""
    unset = get_api_settings({})
    assert unset.daily_generation_limit == DEFAULT_DAILY_GENERATION_LIMIT == 40
    assert unset.demo_daily_generation_limit == DEFAULT_DEMO_DAILY_GENERATION_LIMIT == 20

    blank = get_api_settings({"DAILY_GENERATION_LIMIT": "   ", "DEMO_DAILY_GENERATION_LIMIT": ""})
    assert blank.daily_generation_limit == 40
    assert blank.demo_daily_generation_limit == 20

    custom = get_api_settings(
        {"DAILY_GENERATION_LIMIT": " 25 ", "DEMO_DAILY_GENERATION_LIMIT": "1"}
    )
    assert custom.daily_generation_limit == 25
    assert custom.demo_daily_generation_limit == 1


@pytest.mark.parametrize("raw_value", ["0", "-5", "abc", "3.5", "true", "1_0", "1e2"])
@pytest.mark.parametrize("env_name", ["DAILY_GENERATION_LIMIT", "DEMO_DAILY_GENERATION_LIMIT"])
def test_save_03_daily_limit_env_rejects_invalid_values(env_name: str, raw_value: str) -> None:
    """SAVE-03: invalid daily limit env values raise ValueError naming the setting."""
    with pytest.raises(ValueError, match=env_name):
        get_api_settings({env_name: raw_value})


@pytest.mark.parametrize("bad_value", [0, -1, True, False, 1.5])
def test_save_03_api_settings_rejects_non_positive_or_non_int_limits(
    bad_value: Any,
    test_database_url: URL,
) -> None:
    """SAVE-03: ApiSettings rejects 0, negative, bool, and non-int limit values."""
    with pytest.raises(ValueError, match="daily_generation_limit"):
        ApiSettings(
            database=DatabaseSettings(url=test_database_url), daily_generation_limit=bad_value
        )
    with pytest.raises(ValueError, match="demo_daily_generation_limit"):
        ApiSettings(
            database=DatabaseSettings(url=test_database_url),
            demo_daily_generation_limit=bad_value,
        )


# ---------------------------------------------------------------------------
# Cache (AC-SAVE-01, SAVE-01, SAVE-02)
# ---------------------------------------------------------------------------


def _with_dietary_tags(body: dict[str, Any], tags: list[str]) -> dict[str, Any]:
    return {
        **body,
        "recipes": [{**recipe, "dietary_tags": list(tags)} for recipe in body["recipes"]],
    }


def test_ac_save_01_cache_hit_normalizes_ingredients_and_fresh_replaces(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """AC-SAVE-01, SAVE-01, SAVE-02: normalized shared cache hit and fresh replacement."""
    key = _TestKey()
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    generator = _FakeGenerator()
    now = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url, redis_url=test_redis_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: generator,
            utc_now=lambda: now,
        )
        with TestClient(app) as client:
            req_1 = {
                "ingredients": ["  Cafe\u0301  ", "Tomato", "tomato", "Olive   Oil"],
                "dietary_preferences": ["vegan", "nut_free"],
                "servings": 2,
                "count": 2,
            }
            resp_1 = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_a, email="user-a@example.com"),
                json=req_1,
            )
            assert resp_1.status_code == 200
            body_1 = resp_1.json()
            assert len(generator.recipe_calls) == 1

            # Different user, reordered/lowercased/collapsed/NFC ingredients, reordered prefs.
            req_2 = {
                "ingredients": ["olive oil", "TOMATO", "caf\u00e9"],
                "dietary_preferences": ["nut_free", "vegan"],
                "servings": 2,
                "count": 2,
            }
            resp_2 = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_b, email="user-b@example.com"),
                json=req_2,
            )
            assert resp_2.status_code == 200
            assert resp_2.json() == _with_dietary_tags(body_1, ["nut_free", "vegan"])
            assert len(generator.recipe_calls) == 1

            cache_keys = list(raw_redis.scan_iter(match=f"{RECIPE_CACHE_KEY_PREFIX}*"))
            assert len(cache_keys) == 1
            cache_key = str(cache_keys[0])
            assert len(cache_key.removeprefix(RECIPE_CACHE_KEY_PREFIX)) == 64
            assert "tomato" not in cache_key.lower()
            assert "olive" not in cache_key.lower()
            assert str(user_a) not in cache_key
            assert str(user_b) not in cache_key
            ttl = int(raw_redis.ttl(cache_key))
            assert 86300 <= ttl <= 86400

            # Second user hit the cache so their daily limit key was not created.
            assert raw_redis.get(daily_limit_key(user_a, now)) == "1"
            assert raw_redis.get(daily_limit_key(user_b, now)) is None

            # Fresh request bypasses cache, calls AI, counts 1 unit, and replaces cached answer.
            resp_fresh = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_a, email="user-a@example.com"),
                json={**req_2, "fresh": True},
            )
            assert resp_fresh.status_code == 200
            body_fresh = resp_fresh.json()
            assert body_fresh["recipes"][0]["title"] != body_1["recipes"][0]["title"]
            assert body_fresh != body_1
            assert len(generator.recipe_calls) == 2
            assert raw_redis.get(daily_limit_key(user_a, now)) == "2"

            # Subsequent non-fresh request returns the replaced answer from cache.
            resp_after_fresh = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_b, email="user-b@example.com"),
                json=req_1,
            )
            assert resp_after_fresh.status_code == 200
            assert resp_after_fresh.json() == _with_dietary_tags(body_fresh, ["vegan", "nut_free"])
            assert len(generator.recipe_calls) == 2

            # Failed fresh request returns 503, consumes 1 unit, and keeps previous cache entry.
            generator.set_error(AiUnavailableError("boom"))
            resp_failed_fresh = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_a, email="user-a@example.com"),
                json={**req_1, "fresh": True},
            )
            _assert_error(resp_failed_fresh, status_code=503, code="ai_unavailable")
            assert len(generator.recipe_calls) == 3
            assert raw_redis.get(daily_limit_key(user_a, now)) == "3"

            generator.set_error(None)
            resp_kept = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_b, email="user-b@example.com"),
                json=req_1,
            )
            assert resp_kept.status_code == 200
            assert resp_kept.json() == _with_dietary_tags(body_fresh, ["vegan", "nut_free"])
            assert len(generator.recipe_calls) == 3


def test_save_01_cache_varies_by_model_servings_count_and_never_caches_errors(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """SAVE-01: model, servings, count, ingredients, and preferences partition cache; no errors."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        app_m1 = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                gemini_model="model-a",
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        app_m2 = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                gemini_model="model-b",
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        headers = key.bearer_header(user_id)
        base = {"ingredients": ["tomato"], "dietary_preferences": [], "servings": 2, "count": 2}
        with TestClient(app_m1) as client_m1, TestClient(app_m2) as client_m2:
            assert (
                client_m1.post("/api/recipes/generate", headers=headers, json=base).status_code
                == 200
            )
            assert (
                client_m2.post("/api/recipes/generate", headers=headers, json=base).status_code
                == 200
            )
            assert (
                client_m1.post(
                    "/api/recipes/generate", headers=headers, json={**base, "servings": 4}
                ).status_code
                == 200
            )
            assert (
                client_m1.post(
                    "/api/recipes/generate", headers=headers, json={**base, "count": 1}
                ).status_code
                == 200
            )
            assert (
                client_m1.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={**base, "ingredients": ["pasta"]},
                ).status_code
                == 200
            )
            assert (
                client_m1.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={**base, "dietary_preferences": ["vegan"]},
                ).status_code
                == 200
            )
            assert len(gen.recipe_calls) == 6

            # Errors must never be stored in cache.
            for err_index, (exc, status, code) in enumerate(
                [
                    (AiInvalidResponseError("bad"), 502, "ai_invalid_response"),
                    (AiUnavailableError("down"), 503, "ai_unavailable"),
                    (AiTimeoutError("slow"), 504, "ai_timeout"),
                ]
            ):
                gen.set_error(exc)
                err_payload = {**base, "ingredients": [f"err_ing_{err_index}"]}
                err_resp = client_m1.post(
                    "/api/recipes/generate", headers=headers, json=err_payload
                )
                _assert_error(err_resp, status_code=status, code=code)
                err_key = build_recipe_cache_key(
                    GenerateRecipesRequest.model_validate(err_payload),
                    model="model-a",
                )
                assert raw_redis.get(err_key) is None


@pytest.mark.parametrize(
    "bad_value",
    [
        "{not-json",
        json.dumps({"v": 999, "recipes": [], "inspired_by": []}),
        # Old v1 cache entry without inspired_by must be safely ignored after version bump.
        json.dumps(
            {
                "v": 1,
                "recipes": [
                    {
                        "title": "Old Cached Recipe",
                        "instructions": "Cook.",
                        "ingredients": [{"name": "lentils", "quantity": "1 cup"}],
                        "dietary_tags": ["vegan"],
                        "servings": 2,
                        "total_minutes": 20,
                    }
                ],
            }
        ),
        json.dumps(
            {
                "v": 2,
                "recipes": [
                    {
                        "title": "Bad Inspiration Entry",
                        "instructions": "Cook.",
                        "ingredients": [{"name": "lentils", "quantity": "1 cup"}],
                        "dietary_tags": ["vegan"],
                        "servings": 2,
                        "total_minutes": 20,
                    }
                ],
                "inspired_by": [
                    {
                        "source_id": "1",
                        "title": "Evil",
                        "url": "https://evil.example/meal/1",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "v": 2,
                "recipes": [
                    {
                        "title": "Wrong Servings",
                        "instructions": "Cook.",
                        "ingredients": [{"name": "lentils", "quantity": "1 cup"}],
                        "dietary_tags": ["vegan"],
                        "servings": 4,
                        "total_minutes": 20,
                    }
                ],
                "inspired_by": [],
            }
        ),
        json.dumps(
            {
                "v": 2,
                "recipes": [
                    {
                        "title": "Vegan Chicken Trap",
                        "instructions": "Cook.",
                        "ingredients": [{"name": "chicken breast", "quantity": "200 g"}],
                        "dietary_tags": ["vegan"],
                        "servings": 2,
                        "total_minutes": 20,
                    }
                ],
                "inspired_by": [],
            }
        ),
    ],
)
def test_save_01_broken_or_dietary_invalid_cached_value_is_ignored_and_replaced(
    bad_value: str,
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SAVE-01: broken, old-version, wrong-schema, or dietary-invalid cache is replaced."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()
    payload = {
        "ingredients": ["secret_lentil_token"],
        "dietary_preferences": ["vegan"],
        "servings": 2,
        "count": 1,
    }
    cache_key = build_recipe_cache_key(
        GenerateRecipesRequest.model_validate(payload),
        model="test-model-v1",
    )

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        raw_redis.set(cache_key, bad_value, ex=3600)
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url, redis_url=test_redis_url),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        with caplog.at_level(logging.WARNING), TestClient(app) as client:
            resp = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_id),
                json=payload,
            )
            assert resp.status_code == 200
            assert len(gen.recipe_calls) == 1
            assert resp.json()["recipes"][0]["title"] == "Generated Batch 1 Recipe 1"

            # Cache entry was replaced with valid data so the next call hits cache.
            resp_2 = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(user_id),
                json=payload,
            )
            assert resp_2.status_code == 200
            assert len(gen.recipe_calls) == 1

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings
    assert all("secret_lentil_token" not in msg for msg in warnings)


@pytest.mark.parametrize("bad_fresh", ["yes", 1])
def test_save_02_fresh_rejects_non_boolean(
    bad_fresh: Any,
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """SAVE-02: non-boolean fresh returns 422 validation_error naming fresh."""
    key = _TestKey()
    with fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(jwks.url, test_database_url, redis_url=test_redis_url),
            db_engine=db_engine,
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(uuid.uuid4()),
                json={"ingredients": ["tomato"], "fresh": bad_fresh},
            )
    body = _assert_error(resp, status_code=422, code="validation_error")
    assert "fresh" in {item["field"] for item in body["fields"]}


# ---------------------------------------------------------------------------
# Daily limit (AC-SAVE-02, AC-SAVE-04, SAVE-03 to SAVE-05)
# ---------------------------------------------------------------------------


def test_ac_save_02_concurrent_limit_utc_rollover_and_cached_at_limit(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """AC-SAVE-02, SAVE-03..05: 5 concurrent requests across 2 API instances with limit 3."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()
    clock_state = {"now": datetime(2026, 5, 1, 23, 59, 0, tzinfo=UTC)}

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        app_a = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=3,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
            utc_now=lambda: clock_state["now"],
        )
        app_b = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=3,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
            utc_now=lambda: clock_state["now"],
        )
        headers = key.bearer_header(user_id)
        barrier = threading.Barrier(5)

        def _send(idx: int) -> tuple[int, dict[str, Any], dict[str, Any]]:
            payload = {"ingredients": [f"ingredient-{idx}"], "count": 1}
            target_app = app_a if idx % 2 == 0 else app_b
            client = TestClient(target_app)
            barrier.wait(timeout=5.0)
            resp = client.post("/api/recipes/generate", headers=headers, json=payload)
            return resp.status_code, resp.json(), payload

        with TestClient(app_a), TestClient(app_b), ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(_send, range(5)))

        statuses = sorted(code for code, _body, _payload in results)
        assert statuses == [200, 200, 200, 429, 429]
        assert len(gen.recipe_calls) == 3

        for code, body, _payload in results:
            if code == 429:
                assert set(body.keys()) == {"code", "message", "fields"}
                assert body["code"] == "daily_limit_reached"
                assert body["fields"] == []

        day1_key = f"{DAILY_LIMIT_KEY_PREFIX}{user_id}:2026-05-01"
        assert not day1_key.startswith(("session:", "rq:"))
        assert raw_redis.get(day1_key) == "3"
        ttl = int(raw_redis.ttl(day1_key))
        assert 60 <= ttl <= 180

        # Cached answer still works at the limit; fresh is refused and leaves cache intact.
        cached_payload = next(payload for code, _body, payload in results if code == 200)
        cached_body = next(body for code, body, _payload in results if code == 200)
        with TestClient(app_a) as client:
            hit = client.post("/api/recipes/generate", headers=headers, json=cached_payload)
            assert hit.status_code == 200
            assert hit.json() == cached_body
            assert len(gen.recipe_calls) == 3
            assert raw_redis.get(day1_key) == "3"

            fresh_denied = client.post(
                "/api/recipes/generate",
                headers=headers,
                json={**cached_payload, "fresh": True},
            )
            _assert_error(fresh_denied, status_code=429, code="daily_limit_reached")
            assert len(gen.recipe_calls) == 3
            assert raw_redis.get(day1_key) == "3"

            hit_after = client.post("/api/recipes/generate", headers=headers, json=cached_payload)
            assert hit_after.status_code == 200
            assert hit_after.json() == cached_body

            # Next UTC day resets the limit automatically via a new day key.
            clock_state["now"] = datetime(2026, 5, 2, 0, 0, 1, tzinfo=UTC)
            next_day = client.post(
                "/api/recipes/generate",
                headers=headers,
                json={"ingredients": ["next-day-item"], "count": 1},
            )
            assert next_day.status_code == 200
            assert len(gen.recipe_calls) == 4
            assert raw_redis.get(f"{DAILY_LIMIT_KEY_PREFIX}{user_id}:2026-05-02") == "1"


def test_save_03_demo_account_uses_demo_limit_from_verified_token(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """SAVE-03: demo@example.com (case-insensitive) gets demo limit; forged header ignored."""
    key = _TestKey()
    regular_user = uuid.uuid4()
    demo_user = uuid.uuid4()
    demo_upper_user = uuid.uuid4()
    gen = _FakeGenerator()

    with _clean_redis(test_redis_url), fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=4,
                demo_daily_generation_limit=2,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        with TestClient(app) as client:
            reg_headers = key.bearer_header(regular_user, email="alice@example.com")
            for idx in range(4):
                assert (
                    client.post(
                        "/api/recipes/generate",
                        headers=reg_headers,
                        json={"ingredients": [f"reg-{idx}"], "count": 1},
                    ).status_code
                    == 200
                )
            _assert_error(
                client.post(
                    "/api/recipes/generate",
                    headers=reg_headers,
                    json={"ingredients": ["reg-4"], "count": 1},
                ),
                status_code=429,
                code="daily_limit_reached",
            )

            demo_headers = key.bearer_header(
                demo_user,
                email="demo@example.com",
                extra_headers={"X-Is-Demo": "false"},
            )
            for idx in range(2):
                assert (
                    client.post(
                        "/api/recipes/generate",
                        headers=demo_headers,
                        json={"ingredients": [f"demo-{idx}"], "count": 1},
                    ).status_code
                    == 200
                )
            _assert_error(
                client.post(
                    "/api/recipes/generate",
                    headers=demo_headers,
                    json={"ingredients": ["demo-2"], "count": 1},
                ),
                status_code=429,
                code="daily_limit_reached",
            )

            demo_upper_headers = key.bearer_header(demo_upper_user, email="DEMO@EXAMPLE.COM")
            for idx in range(2):
                assert (
                    client.post(
                        "/api/recipes/generate",
                        headers=demo_upper_headers,
                        json={"ingredients": [f"demo-u-{idx}"], "count": 1},
                    ).status_code
                    == 200
                )
            _assert_error(
                client.post(
                    "/api/recipes/generate",
                    headers=demo_upper_headers,
                    json={"ingredients": ["demo-u-2"], "count": 1},
                ),
                status_code=429,
                code="daily_limit_reached",
            )


def test_save_03_counting_rules_and_refund_on_enqueue_failure(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """SAVE-03, SAVE-04: verify exact counted vs uncounted paths and safe atomic refund."""
    key = _TestKey()
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    gen = _FakeGenerator()
    queue = _RecordingQueue()
    now = datetime(2026, 5, 1, 15, 0, 0, tzinfo=UTC)
    plan_id, entry_id = _seed_meal_plan_with_entry(db_engine, user_id=user_id)
    _other_plan, other_entry = _seed_meal_plan_with_entry(db_engine, user_id=other_user_id)
    unlinked_plan, unlinked_entry = _seed_meal_plan_with_entry(db_engine, user_id=user_id)

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        limit_key = daily_limit_key(user_id, now)
        # Direct refund safety check when key is missing or 0.
        direct_store = DailyLimitStore(raw_redis, utc_now=lambda: now)
        direct_store.refund_key(limit_key)
        assert raw_redis.get(limit_key) is None
        raw_redis.set(limit_key, "0", ex=3600)
        direct_store.refund_key(limit_key)
        assert raw_redis.get(limit_key) is None

        app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=3,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
            job_queue=queue,
            utc_now=lambda: now,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            # 1) Invalid request (422) does not count.
            _assert_error(
                client.post("/api/recipes/generate", headers=headers, json={}),
                status_code=422,
                code="validation_error",
            )
            assert raw_redis.get(limit_key) is None

            # 2) Missing or other user's meal entry (404) does not count.
            _assert_error(
                client.post(
                    f"/api/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe",
                    headers=headers,
                ),
                status_code=404,
                code="not_found",
            )
            _assert_error(
                client.post(
                    f"/api/meal-plans/{_other_plan}/entries/{other_entry}/recipe",
                    headers=headers,
                ),
                status_code=404,
                code="not_found",
            )
            assert raw_redis.get(limit_key) is None

            # 3) Unit 1: AI failure on recipe generate IS counted (not refunded).
            gen.set_error(AiUnavailableError("down"))
            _assert_error(
                client.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={"ingredients": ["fail-once"], "count": 1},
                ),
                status_code=503,
                code="ai_unavailable",
            )
            assert raw_redis.get(limit_key) == "1"

            # 4) Unit 2: Entry recipe generates and counts; repeating does not count or call AI.
            gen.set_error(None)
            calls_before = len(gen.recipe_calls)
            entry_resp = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert entry_resp.status_code == 200
            assert raw_redis.get(limit_key) == "2"
            assert len(gen.recipe_calls) == calls_before + 1

            entry_repeat = client.post(
                f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                headers=headers,
            )
            assert entry_repeat.status_code == 200
            assert entry_repeat.json()["id"] == entry_resp.json()["id"]
            assert raw_redis.get(limit_key) == "2"
            assert len(gen.recipe_calls) == calls_before + 1

            # 5) Enqueue failure returns 503, deletes job row, and refunds the unit.
            app.state.job_queue = _RecordingQueue(error=RuntimeError("queue down"))
            _assert_error(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": ["oats"]},
                ),
                status_code=503,
                code="service_unavailable",
            )
            assert raw_redis.get(limit_key) == "2"
            with db_engine.connect() as conn:
                assert (
                    conn.execute(text("SELECT COUNT(*) FROM app.generation_jobs")).scalar_one() == 0
                )

            # 6) Unit 3: Meal plan starts and counts; 409 job_in_progress does NOT count.
            app.state.job_queue = queue
            plan_resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["oats"]},
            )
            assert plan_resp.status_code == 202
            assert raw_redis.get(limit_key) == "3"

            _assert_error(
                client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": ["rice"]},
                ),
                status_code=409,
                code="job_in_progress",
            )
            assert raw_redis.get(limit_key) == "3"

            # 7) Combined budget exhausted (3/3): unlinked entry recipe gets 429 and skips AI.
            calls_before_denied = len(gen.recipe_calls)
            _assert_error(
                client.post(
                    f"/api/meal-plans/{unlinked_plan}/entries/{unlinked_entry}/recipe",
                    headers=headers,
                ),
                status_code=429,
                code="daily_limit_reached",
            )
            assert len(gen.recipe_calls) == calls_before_denied
            assert raw_redis.get(limit_key) == "3"


def test_save_03_concurrent_job_in_progress_does_not_charge_limit(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """SAVE-03: concurrent meal plan requests -> one 202, one 409, count is exactly 1."""
    key = _TestKey()
    user_id = uuid.uuid4()
    queue = _RecordingQueue()
    now = datetime(2026, 5, 1, 16, 0, 0, tzinfo=UTC)

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=5,
            ),
            db_engine=db_engine,
            job_queue=queue,
            utc_now=lambda: now,
        )
        headers = key.bearer_header(user_id)
        barrier = threading.Barrier(2)

        def _post() -> int:
            client = TestClient(app)
            barrier.wait(timeout=5.0)
            resp = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["rice"]},
            )
            return resp.status_code

        with TestClient(app), ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(lambda _: _post(), range(2)))

        assert statuses == [202, 409]
        assert raw_redis.get(daily_limit_key(user_id, now)) == "1"


def test_ac_save_04_meal_plan_over_limit_returns_429_and_creates_no_job_row(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """AC-SAVE-04, SAVE-04: single and 5 concurrent meal plans over limit return 429, no job."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()
    queue = _RecordingQueue()
    now = datetime(2026, 5, 1, 18, 0, 0, tzinfo=UTC)

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                daily_generation_limit=2,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
            job_queue=queue,
            utc_now=lambda: now,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            for idx in range(2):
                assert (
                    client.post(
                        "/api/recipes/generate",
                        headers=headers,
                        json={"ingredients": [f"used-{idx}"], "count": 1},
                    ).status_code
                    == 200
                )
            single = client.post(
                "/api/meal-plans/generate",
                headers=headers,
                json={"ingredients": ["oats"]},
            )
            _assert_error(single, status_code=429, code="daily_limit_reached")

            barrier = threading.Barrier(5)

            def _post_plan() -> tuple[int, str]:
                thread_client = TestClient(app)
                barrier.wait(timeout=5.0)
                resp = thread_client.post(
                    "/api/meal-plans/generate",
                    headers=headers,
                    json={"ingredients": ["oats"]},
                )
                return resp.status_code, str(resp.json()["code"])

            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(lambda _: _post_plan(), range(5)))

        assert results == [(429, "daily_limit_reached")] * 5
        assert queue.enqueued == []
        assert raw_redis.get(daily_limit_key(user_id, now)) == "2"

    with db_engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app.generation_jobs")).scalar_one() == 0


# ---------------------------------------------------------------------------
# Redis down (AC-SAVE-03, SAVE-06) & Sample mode (SAVE-07)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["closed", "hanging"])
def test_ac_save_03_redis_closed_port_and_hanging_server_still_generate(
    mode: str,
    db_engine: Engine,
    test_database_url: URL,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-SAVE-03, SAVE-06: Redis down/hanging degrades once with short timeout and no user text."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()
    secret_ingredient = "secret_saffron_999"
    plan_id, entry_id = _seed_meal_plan_with_entry(db_engine, user_id=user_id)
    plan_id_2, entry_id_2 = _seed_meal_plan_with_entry(db_engine, user_id=user_id)

    with (
        _hanging_tcp_server() as hang_port,
        fake_jwks_server([key.public_jwk()]) as jwks,
    ):
        bad_port = get_closed_local_port() if mode == "closed" else hang_port
        app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=f"redis://127.0.0.1:{bad_port}/0",
                redis_guard_timeout_seconds=0.25,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        headers = key.bearer_header(user_id)
        with TestClient(app) as client:
            for fresh, entry_pair in [
                (False, (plan_id, entry_id)),
                (True, (plan_id_2, entry_id_2)),
            ]:
                caplog.clear()
                with caplog.at_level(logging.WARNING):
                    start = time.monotonic()
                    resp = client.post(
                        "/api/recipes/generate",
                        headers=headers,
                        json={"ingredients": [secret_ingredient], "count": 1, "fresh": fresh},
                    )
                    elapsed = time.monotonic() - start
                assert resp.status_code == 200
                assert elapsed < 1.0, f"expected single short timeout, took {elapsed:.2f}s"
                warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
                assert len(warnings) == 1, warnings
                assert secret_ingredient not in warnings[0]

                caplog.clear()
                with caplog.at_level(logging.WARNING):
                    start = time.monotonic()
                    entry_resp = client.post(
                        f"/api/meal-plans/{entry_pair[0]}/entries/{entry_pair[1]}/recipe",
                        headers=headers,
                    )
                    elapsed = time.monotonic() - start
                assert entry_resp.status_code == 200
                assert elapsed < 1.0, f"expected single short timeout, took {elapsed:.2f}s"
                entry_warnings = [
                    r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
                ]
                assert len(entry_warnings) == 1, entry_warnings
                assert "Berry Oats" not in entry_warnings[0]


def test_save_07_sample_mode_skips_cache_and_limit(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SAVE-07: sample mode never touches Redis cache or daily limit, even when Redis is down."""
    key = _TestKey()
    user_id = uuid.uuid4()
    gen = _FakeGenerator()
    headers = key.bearer_header(user_id)

    with _clean_redis(test_redis_url) as raw_redis, fake_jwks_server([key.public_jwk()]) as jwks:
        sample_app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                gemini_api_key="",
                daily_generation_limit=1,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        with TestClient(sample_app) as client:
            for _ in range(4):
                resp = client.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={"ingredients": ["tomato"], "count": 1},
                )
                assert resp.status_code == 200
        assert len(gen.recipe_calls) == 4
        assert list(raw_redis.scan_iter(match=f"{RECIPE_CACHE_KEY_PREFIX}*")) == []
        assert list(raw_redis.scan_iter(match=f"{DAILY_LIMIT_KEY_PREFIX}*")) == []

        down_sample_app = create_app(
            settings=_make_settings(
                jwks.url,
                test_database_url,
                redis_url=f"redis://127.0.0.1:{get_closed_local_port()}/0",
                gemini_api_key="",
                daily_generation_limit=1,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        caplog.clear()
        with caplog.at_level(logging.WARNING), TestClient(down_sample_app) as client:
            resp = client.post(
                "/api/recipes/generate",
                headers=headers,
                json={"ingredients": ["tomato"], "count": 1},
            )
            assert resp.status_code == 200
        assert [r for r in caplog.records if r.levelno == logging.WARNING] == []


# ---------------------------------------------------------------------------
# BFF pass-through (SAVE-02, SAVE-04)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "json_body"),
    [
        ("/bff/recipes/generate", {"ingredients": ["tomato"], "fresh": True}),
        ("/bff/meal-plans/generate", {"ingredients": ["tomato"]}),
        (f"/bff/meal-plans/{uuid.uuid4()}/entries/{uuid.uuid4()}/recipe", None),
    ],
)
def test_bff_passes_through_429_and_forwards_fresh(
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """SAVE-02, SAVE-04, GEN-13: BFF passes 429 daily_limit_reached unchanged and forwards fresh."""
    contract = load_bff_contract()
    seen_bodies: list[dict[str, Any]] = []
    limit_body = {
        "code": "daily_limit_reached",
        "message": "You have reached today's generation limit.",
        "fields": [],
    }

    def handler(
        _method: str,
        _req_path: str,
        raw_body: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        if raw_body:
            seen_bodies.append(json.loads(raw_body.decode("utf-8")))
        return (429, json.dumps(limit_body).encode("utf-8"), dict(INTERNAL_HEADERS))

    raw_redis: redis.Redis = redis.Redis.from_url(test_redis_url, decode_responses=True)
    tokens: list[str] = []
    try:
        with stub_core_api(handler) as stub_api:
            app = create_bff_app(
                settings=make_bff_settings(
                    redis_url=test_redis_url,
                    api_url=stub_api.url,
                    auth_url=test_auth_url,
                )
            )
            with TestClient(app) as client:
                token, _user = register_session(client, tokens, prefix="save")
                res = client.post(path, headers=cookie_headers(token), json=json_body)

        assert res.status_code == 429
        assert res.json() == limit_body
        assert_no_internal_headers(res.headers)
        contract_path = re_path_to_contract(path)
        assert_matches_schema(
            contract,
            get_response_schema(contract, contract_path, "post", 429),
            res.json(),
        )
        if path == "/bff/recipes/generate":
            assert seen_bodies == [
                {
                    "ingredients": ["tomato"],
                    "dietary_preferences": [],
                    "notes": None,
                    "servings": 2,
                    "count": 3,
                    "fresh": True,
                }
            ]
    finally:
        keys = [session_key(token) for token in tokens if token]
        if keys:
            raw_redis.delete(*keys)
        raw_redis.close()


def re_path_to_contract(path: str) -> str:
    if path.startswith("/bff/meal-plans/") and path.endswith("/recipe"):
        return "/bff/meal-plans/{plan_id}/entries/{entry_id}/recipe"
    return path
