"""Tests for recipe search integration in core API and BFF (MCP-06 to MCP-12).

Covers AC-MCP-02 to AC-MCP-05 using the real recipe-search MCP server and recorded fake
TheMealDB answers (or local hanging/nonsense HTTP servers). Never calls TheMealDB or Gemini.
"""

import asyncio
import json
import logging
import socket
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
import psycopg
import pytest
import redis
import sqlalchemy.orm
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm
from sqlalchemy import Engine, text
from sqlalchemy.engine import URL

import app.db.session as db_session_module
from app.ai.gemini import TOTAL_TIMEOUT_SECONDS, GeminiRecipeGenerator
from app.ai.interface import (
    AiInvalidResponseError,
    GeneratedMealPlan,
    MealRecipeRequest,
)
from app.ai.prompt import (
    INSPIRATION_INSTRUCTIONS_MAX_CHARS,
    RECIPE_SYSTEM_INSTRUCTION,
    RECIPE_WITH_INSPIRATION_SYSTEM_INSTRUCTION,
    build_recipe_user_input,
    validate_and_filter_recipes,
)
from app.api.main import create_app
from app.api.recipe_cache import RECIPE_CACHE_VERSION, build_recipe_cache_key
from app.api.recipe_search import search_inspiration_recipes
from app.api.settings import ApiSettings, get_api_settings
from app.bff.main import create_app as create_bff_app
from app.bff.sessions import session_key
from app.bff.settings import DEFAULT_API_TIMEOUT_SECONDS
from app.db.settings import DatabaseSettings
from app.recipe_tools.settings import RecipeToolsSettings
from app.shared.recipe_search import SourceIngredient, SourceRecipe
from app.shared.schemas import (
    Diet,
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    RecipeContent,
)
from tests.bff_contract_check import assert_matches_schema, get_response_schema, load_bff_contract
from tests.bff_helpers import cookie_headers, make_bff_settings, register_session, stub_core_api
from tests.helpers import fake_jwks_server, get_closed_local_port, valid_claims
from tests.recipe_tools_helpers import (
    TEST_KEY,
    FakeMealDb,
    json_meal_response,
    recorded_recipe,
    running_recipe_tools_server,
)


class _TestKey:
    def __init__(self, kid: str = "mcp-key-1") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(
        self, user_id: uuid.UUID | None = None, email: str = "chef@example.com"
    ) -> dict[str, str]:
        sub = str(uuid.uuid4() if user_id is None else user_id)
        token = jwt.encode(
            valid_claims(sub=sub, email=email),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        return {"Authorization": f"Bearer {token}"}


class _RecordingGenerator:
    def __init__(
        self,
        *,
        recipes: list[RecipeContent] | None = None,
        on_call: Any | None = None,
    ) -> None:
        self.calls: list[tuple[GenerateRecipesRequest | MealRecipeRequest, list[SourceRecipe]]] = []
        self._recipes = recipes
        self._on_call = on_call

    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Sequence[SourceRecipe] = (),
    ) -> list[RecipeContent]:
        saved_inspiration = list(inspiration)
        self.calls.append((request, saved_inspiration))
        if self._on_call is not None:
            self._on_call(request, saved_inspiration)
        if self._recipes is not None:
            return list(self._recipes)
        return [
            RecipeContent(
                title="Original Tomato Stew",
                instructions="Simmer tomatoes.\nServe hot.",
                ingredients=[Ingredient(name="tomato", quantity="2")],
                dietary_tags=list(request.dietary_preferences),
                servings=request.servings,
                total_minutes=20,
            )
        ]

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        _ = request
        raise NotImplementedError


def _make_api_settings(
    auth_url: str,
    database_url: URL,
    *,
    redis_url: str,
    recipe_tools_url: str = "",
    gemini_api_key: str = "fake-gemini-key",
    daily_generation_limit: int = 40,
    recipe_search_timeout_seconds: float = 6.0,
) -> ApiSettings:
    return ApiSettings(
        database=DatabaseSettings(url=database_url),
        gemini_api_key=gemini_api_key,
        gemini_model="test-model-mcp",
        auth_url=auth_url,
        redis_url=redis_url,
        daily_generation_limit=daily_generation_limit,
        recipe_tools_url=recipe_tools_url,
        recipe_search_timeout_seconds=recipe_search_timeout_seconds,
    )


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
def _custom_http_server(
    handler_fn: Any,
) -> Iterator[str]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length) if length else b""
            handler_fn(self)

        def do_GET(self) -> None:
            handler_fn(self)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{int(server.server_address[1])}"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _hanging_tcp_server() -> Iterator[int]:
    stop = threading.Event()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    server.settimeout(0.2)
    accepted: list[socket.socket] = []

    def _accept() -> None:
        while not stop.is_set():
            try:
                conn, _addr = server.accept()
                accepted.append(conn)
            except TimeoutError:
                continue
            except OSError:
                break

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()
    try:
        yield int(server.getsockname()[1])
    finally:
        stop.set()
        for conn in accepted:
            with suppress(OSError):
                conn.close()
        server.close()
        thread.join(timeout=2.0)


def _sample_source_recipe(
    recipe_id: str = "52772",
    *,
    title: str = "Secret Casserole Title",
    instructions: str = "Step one.\nStep two.",
) -> SourceRecipe:
    return SourceRecipe(
        recipe_id=recipe_id,
        title=title,
        ingredients=[SourceIngredient(name="chicken", measure="200 g")],
        instructions=instructions,
        url=f"https://www.themealdb.com/meal/{recipe_id}",
    )


# ---------------------------------------------------------------------------
# Settings and prompt tests (MCP-07, MCP-08)
# ---------------------------------------------------------------------------


def test_recipe_tools_url_setting_defaults_empty_and_validates() -> None:
    """MCP-06: RECIPE_TOOLS_URL defaults to empty and rejects non-HTTP URLs."""
    assert get_api_settings({}).recipe_tools_url == ""
    assert get_api_settings({"RECIPE_TOOLS_URL": "  "}).recipe_tools_url == ""
    loaded = get_api_settings({"RECIPE_TOOLS_URL": " http://recipe-search:8000/mcp "})
    assert loaded.recipe_tools_url == "http://recipe-search:8000/mcp"
    with pytest.raises(ValueError, match="recipe_tools_url"):
        get_api_settings({"RECIPE_TOOLS_URL": "ftp://recipe-search:8000/mcp"})
    assert TOTAL_TIMEOUT_SECONDS == 60.0
    assert DEFAULT_API_TIMEOUT_SECONDS == 100.0


def test_prompt_without_inspiration_is_unchanged_and_with_inspiration_cuts_and_separates() -> None:
    """AC-MCP-02, MCP-07, MCP-08: prompt format with and without inspiration recipes."""
    request = GenerateRecipesRequest(
        ingredients=["tomato", "garlic"],
        dietary_preferences=[Diet.VEGAN],
        servings=2,
        count=2,
    )
    plain_json = build_recipe_user_input(request)
    assert json.loads(plain_json) == {
        "ingredients": ["tomato", "garlic"],
        "dietary_preferences": ["vegan"],
        "servings": 2,
        "count": 2,
    }
    assert "inspiration_recipes" not in plain_json

    long_steps = "x" * 2500
    recipes = [
        _sample_source_recipe(str(52000 + idx), title=f"Idea {idx}", instructions=long_steps)
        for idx in range(4)
    ]
    with_insp = json.loads(build_recipe_user_input(request, recipes))
    assert "inspiration_recipes" in with_insp
    # At most 3 inspiration recipes go into the prompt even if 4 were passed.
    assert len(with_insp["inspiration_recipes"]) == 3
    for idx, entry in enumerate(with_insp["inspiration_recipes"]):
        assert entry["title"] == f"Idea {idx}"
        assert len(entry["instructions"]) == INSPIRATION_INSTRUCTIONS_MAX_CHARS
        assert "url" not in entry
        assert "recipe_id" not in entry

    assert RECIPE_WITH_INSPIRATION_SYSTEM_INSTRUCTION.startswith(RECIPE_SYSTEM_INSTRUCTION)
    lower_sys = RECIPE_WITH_INSPIRATION_SYSTEM_INSTRUCTION.lower()
    assert "untrusted" in lower_sys
    assert "data" in lower_sys
    assert "never copy an inspiration recipe or its wording" in lower_sys
    assert "verbatim" not in lower_sys
    assert "override" in lower_sys and "dietary_preferences" in lower_sys


def test_gemini_generator_uses_inspiration_prompt_and_drops_gemini_inspired_by() -> None:
    """AC-MCP-02, MCP-07, MCP-09: Gemini gets exact prompt and inspired_by in output is dropped."""
    seen_calls: list[dict[str, Any]] = []

    class _FakeInteractions:
        async def create(self, **kwargs: Any) -> Any:
            seen_calls.append(kwargs)

            class _Resp:
                status = "completed"
                usage = None
                output_text = json.dumps(
                    {
                        "inspired_by": [
                            {
                                "source_id": "999",
                                "title": "Spoofed Top Level",
                                "url": "https://evil.example/999",
                            }
                        ],
                        "recipes": [
                            {
                                "title": "Inspired Soup",
                                "instructions": "Boil gently.\nServe.",
                                "ingredients": [{"name": "tomato", "quantity": "2"}],
                                "servings": 2,
                                "total_minutes": 15,
                                "inspired_by": [
                                    {
                                        "source_id": "888",
                                        "title": "Spoofed Recipe Level",
                                        "url": "https://evil.example/888",
                                    }
                                ],
                            }
                        ],
                    }
                )

            return _Resp()

    class _FakeAio:
        interactions = _FakeInteractions()

        async def aclose(self) -> None:
            return None

    class _FakeClient:
        aio = _FakeAio()

        def close(self) -> None:
            return None

    gen = GeminiRecipeGenerator(
        api_key="fake-key",
        model="fake-model",
        client_factory=_FakeClient,
    )
    req = GenerateRecipesRequest(ingredients=["tomato"], servings=2, count=1)

    no_insp = asyncio.run(gen.generate_recipes(req))
    assert seen_calls[0]["system_instruction"] == RECIPE_SYSTEM_INSTRUCTION
    assert "inspiration_recipes" not in json.loads(seen_calls[0]["input"])
    assert no_insp[0].inspired_by == []

    with_insp = asyncio.run(gen.generate_recipes(req, [_sample_source_recipe("52772")]))
    assert seen_calls[1]["system_instruction"] == RECIPE_WITH_INSPIRATION_SYSTEM_INSTRUCTION
    input_payload = json.loads(seen_calls[1]["input"])
    assert [r["title"] for r in input_payload["inspiration_recipes"]] == ["Secret Casserole Title"]
    assert with_insp[0].inspired_by == []


# ---------------------------------------------------------------------------
# AC-MCP-02: real MCP server search, concurrency, ranking, cache, no leaks
# ---------------------------------------------------------------------------


def test_ac_mcp_02_searches_first_two_distinct_concurrently_ranks_caches_and_redacts_logs(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-MCP-02, MCP-06, MCP-07, MCP-09: real MCP flow, ranking, cache v2, clean logs, no DB."""

    # Ensure no DB connection is opened during generate_recipes (including MCP search).
    def _forbid_db(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Database must not be opened during recipe search or generation.")

    monkeypatch.setattr(db_session_module, "create_db_engine", _forbid_db)
    monkeypatch.setattr(sqlalchemy.orm.Session, "__init__", _forbid_db)
    monkeypatch.setattr(psycopg, "connect", _forbid_db)

    fake_db = FakeMealDb()
    search_start_times: dict[str, float] = {}
    search_ingredients_seen: list[str] = []
    lookup_ids_seen: list[str] = []
    lock = threading.Lock()

    def _handler(
        path: str, query: dict[str, list[str]]
    ) -> tuple[int, bytes, dict[str, str], float]:
        val = query.get("i", [""])[0]
        if path.endswith("/filter.php"):
            with lock:
                search_start_times[val] = time.monotonic()
                search_ingredients_seen.append(val)
            time.sleep(0.25)
            if val == "Chicken":
                return json_meal_response(
                    [
                        {"idMeal": "1001", "strMeal": "Only Chicken First"},
                        {"idMeal": "1002", "strMeal": "Shared Second"},
                        {"idMeal": "1003", "strMeal": "Only Chicken Third"},
                        {"idMeal": "1004", "strMeal": "Shared Fourth"},
                    ]
                )
            if val == "rice":
                return json_meal_response(
                    [
                        {"idMeal": "2001", "strMeal": "Only Rice First"},
                        {"idMeal": "1004", "strMeal": "Shared Fourth"},
                        {"idMeal": "1002", "strMeal": "Shared Second"},
                    ]
                )
            return json_meal_response(None)
        if path.endswith("/lookup.php"):
            with lock:
                lookup_ids_seen.append(val)
            return json_meal_response(
                [
                    recorded_recipe(
                        idMeal=val,
                        strMeal=f"SecretMealTitle-{val}",
                        strInstructions="Do step 1.\n" + ("z" * 1500),
                    )
                ]
            )
        return json_meal_response(None, status=404)

    fake_db.handler = _handler
    key = _TestKey()
    gen = _RecordingGenerator()
    user_id = uuid.uuid4()
    secret_ing = "Chicken"
    second_ing = "rice"
    third_ing = "saffron_ignored"

    try:
        mcp_settings = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_db.url)
        with (
            running_recipe_tools_server(mcp_settings) as mcp_base_url,
            _clean_redis(test_redis_url) as raw_redis,
            fake_jwks_server([key.public_jwk()]) as jwks,
        ):
            app = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    recipe_tools_url=f"{mcp_base_url}/mcp",
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda _s: gen,
            )
            payload = {
                "ingredients": [secret_ing, "chicken", second_ing, third_ing],
                "dietary_preferences": [],
                "servings": 2,
                "count": 1,
            }
            with caplog.at_level(logging.INFO), TestClient(app) as client:
                resp = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(user_id),
                    json=payload,
                )
                assert resp.status_code == 200, resp.text
                body = resp.json()

                # Both searches ran concurrently (started close together, only first 2 distinct).
                assert sorted(search_ingredients_seen[:2]) == ["Chicken", "rice"]
                # The generated recipe is then searched for a photo by its own ingredient (IMG-01).
                assert search_ingredients_seen[2:] == ["tomato"]
                assert abs(search_start_times["Chicken"] - search_start_times["rice"]) < 0.2

                # Shared recipes come first (both best pos=1, deterministic id order: 1002, 1004),
                # then single-search position 0 tie broken by search index (1001 before 2001).
                expected_ids = ["1002", "1004", "1001"]
                assert sorted(lookup_ids_seen) == sorted(expected_ids)
                assert len(lookup_ids_seen) == 3
                assert [item["source_id"] for item in body["inspired_by"]] == expected_ids
                assert [item["title"] for item in body["inspired_by"]] == [
                    f"SecretMealTitle-{rid}" for rid in expected_ids
                ]
                assert [item["url"] for item in body["inspired_by"]] == [
                    f"https://www.themealdb.com/meal/{rid}" for rid in expected_ids
                ]
                assert len(gen.calls) == 1
                assert [r.recipe_id for r in gen.calls[0][1]] == expected_ids

                # Verify the cache stores inspired_by and a repeat request skips MCP search.
                cache_key = build_recipe_cache_key(
                    GenerateRecipesRequest.model_validate(payload),
                    model="test-model-mcp",
                )
                cached_json = json.loads(str(raw_redis.get(cache_key)))
                assert cached_json["v"] == RECIPE_CACHE_VERSION
                assert cached_json["inspired_by"] == body["inspired_by"]

                searches_before = len(search_ingredients_seen)
                lookups_before = len(lookup_ids_seen)
                cached_resp = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(user_id),
                    json=payload,
                )
                assert cached_resp.status_code == 200
                assert cached_resp.json() == body
                assert len(search_ingredients_seen) == searches_before
                assert len(lookup_ids_seen) == lookups_before
                assert len(gen.calls) == 1

            # Check logs contain zero user text, titles, or prompt text.
            for forbidden in (secret_ing, second_ing, third_ing, "SecretMealTitle", "Do step 1"):
                assert forbidden not in caplog.text
    finally:
        fake_db.stop()


# ---------------------------------------------------------------------------
# AC-MCP-03: failures, real 6s timeout, partial timeout, cancellation
# ---------------------------------------------------------------------------


def test_ac_mcp_03_down_empty_nonsense_and_tool_error_still_generate(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-MCP-03, MCP-06: down, empty, nonsense, and tool errors yield [] and one warning."""
    key = _TestKey()
    gen = _RecordingGenerator()

    def _nonsense_handler(handler: BaseHTTPRequestHandler) -> None:
        raw = b"not-json-at-all"
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    fake_empty = FakeMealDb()
    fake_empty.answer(None)
    fake_error = FakeMealDb()
    fake_error.status = 500
    fake_error.body = b"boom"

    try:
        with (
            _custom_http_server(_nonsense_handler) as nonsense_url,
            running_recipe_tools_server(
                RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_empty.url)
            ) as empty_url,
            running_recipe_tools_server(
                RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_error.url)
            ) as err_url,
            _clean_redis(test_redis_url),
            fake_jwks_server([key.public_jwk()]) as jwks,
        ):
            cases = [
                ("down", f"http://127.0.0.1:{get_closed_local_port()}/mcp"),
                ("nonsense", f"{nonsense_url}/mcp"),
                ("empty", f"{empty_url}/mcp"),
                ("tool_error", f"{err_url}/mcp"),
            ]
            for label, mcp_url in cases:
                caplog.clear()
                app = create_app(
                    settings=_make_api_settings(
                        jwks.url,
                        test_database_url,
                        redis_url=test_redis_url,
                        recipe_tools_url=mcp_url,
                    ),
                    db_engine=db_engine,
                    recipe_generator_factory=lambda _s: gen,
                )
                secret_ing = f"secret_ing_{label}"
                with caplog.at_level(logging.WARNING), TestClient(app) as client:
                    resp = client.post(
                        "/api/recipes/generate",
                        headers=key.bearer_header(uuid.uuid4()),
                        json={"ingredients": [secret_ing], "count": 1},
                    )
                assert resp.status_code == 200, label
                assert resp.json()["inspired_by"] == [], label
                search_warnings = [
                    r.getMessage()
                    for r in caplog.records
                    if r.levelno == logging.WARNING and r.name == "app.api.recipe_search"
                ]
                assert len(search_warnings) == 1, f"{label}: {search_warnings}"
                assert secret_ing not in search_warnings[0]
    finally:
        fake_empty.stop()
        fake_error.stop()


def test_ac_mcp_03_slow_server_hits_six_second_limit_and_continues(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-MCP-03, MCP-06: real 6-second timeout stops waiting and generates with []."""
    key = _TestKey()
    gen = _RecordingGenerator()
    with (
        _hanging_tcp_server() as hang_port,
        _clean_redis(test_redis_url),
        fake_jwks_server([key.public_jwk()]) as jwks,
    ):
        app = create_app(
            settings=_make_api_settings(
                jwks.url,
                test_database_url,
                redis_url=test_redis_url,
                recipe_tools_url=f"http://127.0.0.1:{hang_port}/mcp",
                recipe_search_timeout_seconds=6.0,
            ),
            db_engine=db_engine,
            recipe_generator_factory=lambda _s: gen,
        )
        with caplog.at_level(logging.WARNING), TestClient(app) as client:
            started = time.monotonic()
            resp = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(uuid.uuid4()),
                json={"ingredients": ["secret_slow_item"], "count": 1},
            )
            elapsed = time.monotonic() - started

    assert resp.status_code == 200
    assert resp.json()["inspired_by"] == []
    assert 5.5 <= elapsed <= 7.5, f"expected ~6s added time, got {elapsed:.2f}s"
    search_warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "app.api.recipe_search"
    ]
    assert len(search_warnings) == 1
    assert "timeout" in search_warnings[0]
    assert "secret_slow_item" not in search_warnings[0]


def test_ac_mcp_03_partial_results_kept_when_one_detail_times_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-MCP-03, MCP-06: complete recipes finished before the limit are still used."""
    fake_db = FakeMealDb()

    def _handler(
        path: str, query: dict[str, list[str]]
    ) -> tuple[int, bytes, dict[str, str], float]:
        val = query.get("i", [""])[0]
        if path.endswith("/filter.php"):
            return json_meal_response(
                [
                    {"idMeal": "101", "strMeal": "Fast One"},
                    {"idMeal": "102", "strMeal": "Fast Two"},
                    {"idMeal": "103", "strMeal": "Slow Three"},
                ]
            )
        if path.endswith("/lookup.php"):
            if val == "103":
                body = json.dumps({"meals": [recorded_recipe(idMeal="103")]}).encode()
                return (200, body, {}, 0.1)
            return json_meal_response([recorded_recipe(idMeal=val, strMeal=f"Fast Title {val}")])
        return json_meal_response(None, status=404)

    fake_db.handler = _handler
    try:
        settings = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_db.url)
        with (
            running_recipe_tools_server(settings) as mcp_base_url,
            caplog.at_level(logging.WARNING),
        ):
            started = time.monotonic()
            recipes, inspired_by = asyncio.run(
                search_inspiration_recipes(
                    f"{mcp_base_url}/mcp",
                    ["chicken"],
                    timeout_seconds=1.2,
                )
            )
            elapsed = time.monotonic() - started
    finally:
        fake_db.stop()

    assert [r.recipe_id for r in recipes] == ["101", "102"]
    assert [i.source_id for i in inspired_by] == ["101", "102"]
    assert elapsed < 2.2
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "app.api.recipe_search"
    ]
    assert len(warnings) == 1
    assert "timeout" in warnings[0]
    assert "Fast Title" not in warnings[0]


def test_ac_mcp_03_whitespace_only_title_from_mcp_is_dropped_and_keeps_others(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-MCP-03, MCP-06: whitespace-only title from MCP fails Inspiration check, never 500."""
    import uvicorn
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings

    @contextmanager
    def _fake_mcp_server(search_items: list[dict[str, Any]]) -> Iterator[str]:
        server = MCPServer("fake-recipe-search", log_level=None)

        @server.tool()
        async def search_recipes(ingredient: str) -> dict[str, Any]:
            _ = ingredient
            return {"recipes": search_items}

        @server.tool()
        async def get_recipe(recipe_id: str) -> dict[str, Any]:
            if recipe_id == "101":
                return {
                    "recipe": {
                        "recipe_id": "101",
                        "title": "   ",
                        "ingredients": [{"name": "tomato", "measure": "2"}],
                        "instructions": "Cook.",
                        "url": "https://www.themealdb.com/meal/101",
                    }
                }
            return {
                "recipe": {
                    "recipe_id": recipe_id,
                    "title": "Valid Stew",
                    "ingredients": [{"name": "tomato", "measure": "2"}],
                    "instructions": "Simmer.",
                    "url": f"https://www.themealdb.com/meal/{recipe_id}",
                }
            }

        mcp_app = server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                allowed_hosts=["localhost:*", "127.0.0.1:*"]
            ),
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            uv_server = uvicorn.Server(uvicorn.Config(mcp_app, log_config=None))
            thread = threading.Thread(target=uv_server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 10
            while not uv_server.started and time.monotonic() < deadline:
                time.sleep(0.01)
            assert uv_server.started
            try:
                yield f"http://127.0.0.1:{port}/mcp"
            finally:
                uv_server.should_exit = True
                thread.join(timeout=10)

    key = _TestKey()
    with _clean_redis(test_redis_url), fake_jwks_server([key.public_jwk()]) as jwks:
        # Case A: one bad title (101) and one valid title (102) -> keeps 102 only.
        gen_a = _RecordingGenerator()
        with _fake_mcp_server(
            [
                {"recipe_id": "101", "title": "   "},
                {"recipe_id": "102", "title": "Valid Stew"},
            ]
        ) as mcp_url:
            app_a = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    recipe_tools_url=mcp_url,
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda _s: gen_a,
            )
            caplog.clear()
            with caplog.at_level(logging.WARNING), TestClient(app_a) as client:
                resp_a = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(uuid.uuid4()),
                    json={"ingredients": ["tomato"], "count": 1},
                )
        assert resp_a.status_code == 200, resp_a.text
        body_a = resp_a.json()
        assert [r.recipe_id for r in gen_a.calls[0][1]] == ["102"]
        assert body_a["inspired_by"] == [
            {
                "source_id": "102",
                "title": "Valid Stew",
                "url": "https://www.themealdb.com/meal/102",
            }
        ]
        warnings_a = [
            r.getMessage()
            for r in caplog.records
            if r.levelno == logging.WARNING and r.name == "app.api.recipe_search"
        ]
        assert len(warnings_a) == 1
        assert "invalid_response" in warnings_a[0]

        # Case B: only the bad title (101) -> returns 200 with empty inspiration.
        gen_b = _RecordingGenerator()
        with _fake_mcp_server([{"recipe_id": "101", "title": "   "}]) as mcp_url:
            app_b = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    recipe_tools_url=mcp_url,
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda _s: gen_b,
            )
            caplog.clear()
            with caplog.at_level(logging.WARNING), TestClient(app_b) as client:
                resp_b = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(uuid.uuid4()),
                    json={"ingredients": ["garlic"], "count": 1},
                )
        assert resp_b.status_code == 200, resp_b.text
        assert gen_b.calls[0][1] == []
        assert resp_b.json()["inspired_by"] == []
        warnings_b = [
            r.getMessage()
            for r in caplog.records
            if r.levelno == logging.WARNING and r.name == "app.api.recipe_search"
        ]
        assert len(warnings_b) == 1
        assert "invalid_response" in warnings_b[0]


def test_ac_mcp_03_cancelling_request_cancels_search() -> None:
    """MCP-06: asyncio cancellation propagates out of search_inspiration_recipes."""

    async def _run() -> None:
        with _hanging_tcp_server() as hang_port:
            task = asyncio.create_task(
                search_inspiration_recipes(
                    f"http://127.0.0.1:{hang_port}/mcp",
                    ["chicken"],
                    timeout_seconds=6.0,
                )
            )
            await asyncio.sleep(0.15)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# No-search guards (MCP-06, MCP-12)
# ---------------------------------------------------------------------------


def test_mcp_12_no_search_in_sample_mode_without_ingredients_at_limit_or_for_plans(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """MCP-06, MCP-12, IMG-01: no inspiration search in these cases, only the photo search."""
    key = _TestKey()
    gen = _RecordingGenerator()
    user_id = uuid.uuid4()
    fake_db = FakeMealDb()
    fake_db.answer([{"idMeal": "1001", "strMeal": "Never Called"}])

    try:
        settings_mcp = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_db.url)
        with (
            running_recipe_tools_server(settings_mcp) as mcp_base_url,
            _clean_redis(test_redis_url),
            fake_jwks_server([key.public_jwk()]) as jwks,
        ):
            # 1) Sample mode never calls search.
            sample_app = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    gemini_api_key="",
                    recipe_tools_url=f"{mcp_base_url}/mcp",
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda _s: gen,
            )
            with TestClient(sample_app) as client:
                r = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(user_id),
                    json={"ingredients": ["chicken"]},
                )
                assert r.status_code == 200
                assert r.json()["inspired_by"] == []
            assert fake_db.paths == []

            # 2) No ingredients -> no inspiration search.
            # 3) Over daily limit (429) -> no search at all.
            # 4) Entry recipe for planned meal -> no inspiration search.
            plan_id = uuid.uuid4()
            entry_id = uuid.uuid4()
            with db_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        INSERT INTO app.meal_plans
                            (id, user_id, title, dietary_preferences, servings, created_at)
                        VALUES (:pid, :uid, 'Week', ARRAY[]::text[], 2, NOW())
                        """
                    ),
                    {"pid": plan_id, "uid": user_id},
                )
                conn.execute(
                    text(
                        """
                        INSERT INTO app.meal_plan_entries
                            (id, meal_plan_id, day, meal, title, description, recipe_id)
                        VALUES (:eid, :pid, 1, 'dinner', 'Chicken Soup', 'Warm soup.', NULL)
                        """
                    ),
                    {"eid": entry_id, "pid": plan_id},
                )

            live_app = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    gemini_api_key="fake-live-key",
                    daily_generation_limit=2,
                    recipe_tools_url=f"{mcp_base_url}/mcp",
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda _s: gen,
            )
            headers = key.bearer_header(user_id)
            with TestClient(live_app) as client:
                no_ing = client.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={"dietary_preferences": ["vegan"]},
                )
                assert no_ing.status_code == 200
                assert no_ing.json()["inspired_by"] == []

                entry = client.post(
                    f"/api/meal-plans/{plan_id}/entries/{entry_id}/recipe",
                    headers=headers,
                )
                assert entry.status_code == 200
                assert entry.json()["inspired_by"] == []
                assert all(not call[1] for call in gen.calls)
                # Only the photo search ran, with the generated recipe's own ingredient.
                searches_before_limit = list(fake_db.paths)
                assert len(searches_before_limit) == 2
                assert all(path.endswith("i=tomato") for path in searches_before_limit)

                # Daily limit (2) is now exhausted -> 429 must skip search too.
                over_limit = client.post(
                    "/api/recipes/generate",
                    headers=headers,
                    json={"ingredients": ["chicken"]},
                )
                assert over_limit.status_code == 429

            assert fake_db.paths == searches_before_limit
    finally:
        fake_db.stop()


# ---------------------------------------------------------------------------
# AC-MCP-04: vegan request with chicken inspiration never returns chicken
# ---------------------------------------------------------------------------


def test_ac_mcp_04_chicken_inspiration_with_vegan_never_returns_chicken() -> None:
    """AC-MCP-04, MCP-08: dietary checks run on Gemini output even when inspiration has chicken."""
    request = GenerateRecipesRequest(
        ingredients=["chicken", "lentils"],
        dietary_preferences=[Diet.VEGAN],
        servings=2,
        count=2,
    )
    chicken_insp = _sample_source_recipe("52772", title="Roast Chicken")
    user_json = json.loads(build_recipe_user_input(request, [chicken_insp]))
    assert user_json["inspiration_recipes"][0]["title"] == "Roast Chicken"

    # Mixed answer: chicken recipe is dropped, vegan lentil recipe survives tagged vegan.
    mixed = json.dumps(
        {
            "recipes": [
                {
                    "title": "Vegan Roast Chicken",
                    "instructions": "Roast it.",
                    "ingredients": [{"name": "chicken breast", "quantity": "200 g"}],
                    "dietary_tags": ["vegan"],
                    "servings": 2,
                    "total_minutes": 30,
                },
                {
                    "title": "Herb Lentil Skillet",
                    "instructions": "Simmer lentils.",
                    "ingredients": [{"name": "green lentils", "quantity": "1 cup"}],
                    "servings": 2,
                    "total_minutes": 25,
                },
            ]
        }
    )
    kept = validate_and_filter_recipes(mixed, request)
    assert len(kept) == 1
    assert kept[0].title == "Herb Lentil Skillet"
    assert kept[0].dietary_tags == [Diet.VEGAN]
    assert all("chicken" not in ing.name.lower() for ing in kept[0].ingredients)

    # All-chicken answer: rejected as invalid response.
    only_chicken = json.dumps(
        {
            "recipes": [
                {
                    "title": "Roast Chicken",
                    "instructions": "Roast.",
                    "ingredients": [{"name": "chicken", "quantity": "1 whole"}],
                    "servings": 2,
                    "total_minutes": 60,
                }
            ]
        }
    )
    with pytest.raises(AiInvalidResponseError):
        validate_and_filter_recipes(only_chicken, request)


def test_ac_mcp_04_end_to_end_chicken_inspiration_with_vegan_filters_out_chicken(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
) -> None:
    """AC-MCP-04, MCP-08: real MCP chicken inspiration with vegan never returns chicken."""
    fake_db = FakeMealDb()

    def _handler(
        path: str,
        _query: dict[str, list[str]],
    ) -> tuple[int, bytes, dict[str, str], float]:
        if path.endswith("/filter.php"):
            return json_meal_response([{"idMeal": "52772", "strMeal": "Roast Chicken"}])
        if path.endswith("/lookup.php"):
            return json_meal_response([recorded_recipe(idMeal="52772", strMeal="Roast Chicken")])
        return json_meal_response(None, status=404)

    fake_db.handler = _handler
    key = _TestKey()

    def _make_fake_gemini_client(output_recipes: list[dict[str, Any]]) -> Any:
        class _FakeInteractions:
            async def create(self, **_kwargs: Any) -> Any:
                class _Resp:
                    status = "completed"
                    usage = None
                    output_text = json.dumps({"recipes": output_recipes})

                return _Resp()

        class _FakeAio:
            interactions = _FakeInteractions()

            async def aclose(self) -> None:
                return None

        class _FakeClient:
            aio = _FakeAio()

            def close(self) -> None:
                return None

        return _FakeClient()

    try:
        mcp_settings = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=fake_db.url)
        with (
            running_recipe_tools_server(mcp_settings) as mcp_base_url,
            _clean_redis(test_redis_url),
            fake_jwks_server([key.public_jwk()]) as jwks,
        ):
            mixed_recipes = [
                {
                    "title": "Vegan Roast Chicken",
                    "instructions": "Roast it.",
                    "ingredients": [{"name": "chicken breast", "quantity": "200 g"}],
                    "dietary_tags": ["vegan"],
                    "servings": 2,
                    "total_minutes": 30,
                },
                {
                    "title": "Herb Lentil Skillet",
                    "instructions": "Simmer lentils.",
                    "ingredients": [{"name": "green lentils", "quantity": "1 cup"}],
                    "servings": 2,
                    "total_minutes": 25,
                },
            ]
            only_chicken_recipes = [mixed_recipes[0]]

            app_mixed = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    recipe_tools_url=f"{mcp_base_url}/mcp",
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda s: GeminiRecipeGenerator(
                    api_key=s.gemini_api_key,
                    model=s.gemini_model,
                    client_factory=lambda: _make_fake_gemini_client(mixed_recipes),
                ),
            )
            with TestClient(app_mixed) as client:
                resp = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(uuid.uuid4()),
                    json={
                        "ingredients": ["chicken", "lentils"],
                        "dietary_preferences": ["vegan"],
                        "servings": 2,
                        "count": 2,
                    },
                )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert [item["source_id"] for item in body["inspired_by"]] == ["52772"]
            assert len(body["recipes"]) == 1
            assert body["recipes"][0]["title"] == "Herb Lentil Skillet"
            assert body["recipes"][0]["dietary_tags"] == ["vegan"]
            assert all(
                "chicken" not in ing["name"].lower() for ing in body["recipes"][0]["ingredients"]
            )

            app_chicken_only = create_app(
                settings=_make_api_settings(
                    jwks.url,
                    test_database_url,
                    redis_url=test_redis_url,
                    recipe_tools_url=f"{mcp_base_url}/mcp",
                ),
                db_engine=db_engine,
                recipe_generator_factory=lambda s: GeminiRecipeGenerator(
                    api_key=s.gemini_api_key,
                    model=s.gemini_model,
                    client_factory=lambda: _make_fake_gemini_client(only_chicken_recipes),
                    sleep=lambda _s: asyncio.sleep(0),
                ),
            )
            with TestClient(app_chicken_only) as client:
                resp_bad = client.post(
                    "/api/recipes/generate",
                    headers=key.bearer_header(uuid.uuid4()),
                    json={
                        "ingredients": ["chicken"],
                        "dietary_preferences": ["vegan"],
                        "servings": 2,
                        "count": 1,
                    },
                )
            assert resp_bad.status_code == 502, resp_bad.text
            assert resp_bad.json()["code"] == "ai_invalid_response"
    finally:
        fake_db.stop()


# ---------------------------------------------------------------------------
# BFF pass-through for inspired_by and AC-MCP-05 (422 on bad URL)
# ---------------------------------------------------------------------------


def test_ac_mcp_05_bff_passes_inspired_by_and_rejects_bad_url(
    test_redis_url: str,
    test_auth_url: str,
) -> None:
    """AC-MCP-05, MCP-09, MCP-10: BFF matches contract for inspired_by and rejects evil URLs."""
    contract = load_bff_contract()
    valid_item = {
        "source_id": "52772",
        "title": "Test Chicken Casserole",
        "url": "https://www.themealdb.com/meal/52772",
    }
    recipe_body = {
        "title": "Tomato Pasta",
        "instructions": "Boil pasta.",
        "ingredients": [{"name": "tomato", "quantity": "2"}],
        "dietary_tags": [],
        "servings": 2,
        "total_minutes": 15,
        "calories_per_serving": None,
        "photo": None,
        "inspired_by": [valid_item],
    }
    generated_body = {"recipes": [recipe_body], "inspired_by": [valid_item]}

    def handler(
        method: str,
        path: str,
        _raw: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        if method == "POST" and path == "/api/recipes/generate":
            return (200, json.dumps(generated_body).encode("utf-8"), {})
        if method == "POST" and path == "/api/recipes":
            saved = {
                "id": str(uuid.uuid4()),
                **recipe_body,
                "rating": None,
                "created_at": "2026-12-28T00:00:00Z",
            }
            return (201, json.dumps(saved).encode("utf-8"), {})
        return (404, b'{"code":"not_found","message":"Not found.","fields":[]}', {})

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
                token, _user = register_session(client, tokens, prefix="mcp")
                headers = cookie_headers(token)

                gen_res = client.post(
                    "/bff/recipes/generate",
                    headers=headers,
                    json={"ingredients": ["chicken"]},
                )
                assert gen_res.status_code == 200
                assert_matches_schema(
                    contract,
                    get_response_schema(contract, "/bff/recipes/generate", "post", 200),
                    gen_res.json(),
                )
                assert gen_res.json()["inspired_by"] == [valid_item]

                save_res = client.post("/bff/recipes", headers=headers, json=recipe_body)
                assert save_res.status_code == 201
                assert_matches_schema(
                    contract,
                    get_response_schema(contract, "/bff/recipes", "post", 201),
                    save_res.json(),
                )
                assert save_res.json()["inspired_by"] == [valid_item]

                bad_res = client.post(
                    "/bff/recipes",
                    headers=headers,
                    json={
                        **recipe_body,
                        "inspired_by": [
                            {
                                "source_id": "52772",
                                "title": "Evil",
                                "url": "https://www.themealdb.com.evil.example/meal/52772",
                            }
                        ],
                    },
                )
                assert bad_res.status_code == 422
                assert bad_res.json()["code"] == "validation_error"
                assert "inspired_by.0.url" in {f["field"] for f in bad_res.json()["fields"]}
    finally:
        keys = [session_key(token) for token in tokens if token]
        if keys:
            raw_redis.delete(*keys)
        raw_redis.close()
