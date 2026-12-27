import asyncio
import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import redis
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.engine import URL

from app.ai.gemini import TOTAL_TIMEOUT_SECONDS
from app.ai.interface import GeneratedMealPlan, MealRecipeRequest, RecipeGenerator
from app.api.main import create_app as create_api_app
from app.api.settings import ApiSettings
from app.bff.clients import AuthClient
from app.bff.main import create_app as create_bff_app
from app.bff.sessions import SessionData, session_key
from app.bff.settings import DEFAULT_API_TIMEOUT_SECONDS, BffSettings
from app.db.settings import DatabaseSettings
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE
from app.shared.recipe_search import SourceRecipe
from app.shared.schemas import (
    GenerateMealPlanRequest,
    GenerateRecipesRequest,
    Ingredient,
    RecipeContent,
)
from tests.helpers import get_closed_local_port

REPO_ROOT = Path(__file__).resolve().parents[2]
BFF_CONTRACT_PATH = REPO_ROOT / "docs" / "api" / "bff.openapi.yaml"
NGINX_CONF_PATH = REPO_ROOT / "frontend" / "nginx.conf"

_INTERNAL_HEADERS = {
    "X-Internal-Secret": "leak-should-not-appear",
    "X-Upstream-Trace": "trace-12345",
    "Server": "internal-core-api",
    "WWW-Authenticate": "Bearer",
}

_SAMPLE_RECIPE_PAYLOAD: dict[str, Any] = {
    "title": "Tomato Garlic Toast",
    "instructions": "Toast bread.\nTop with sliced tomato and garlic.",
    "ingredients": [
        {"name": "bread", "quantity": "2 slices"},
        {"name": "tomato", "quantity": "1 medium"},
        {"name": "garlic", "quantity": None},
    ],
    "dietary_tags": ["vegan", "dairy_free"],
    "servings": 2,
    "total_minutes": 10,
}


# ---------------------------------------------------------------------------
# Minimal OpenAPI response schema validator for signed-in BFF responses
# ---------------------------------------------------------------------------


def _load_bff_contract() -> dict[str, Any]:
    with BFF_CONTRACT_PATH.open(encoding="utf-8") as handle:
        doc = yaml.safe_load(handle)
    assert isinstance(doc, dict)
    return doc


def _resolve_ref(doc: dict[str, Any], ref: str) -> Any:
    assert ref.startswith("#/"), f"Unsupported ref: {ref}"
    node: Any = doc
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        node = node[key]
    return node


def _resolve_schema(doc: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in schema:
        target = _resolve_ref(doc, str(schema["$ref"]))
        assert isinstance(target, dict)
        return _resolve_schema(doc, target)
    return schema


def _get_response_schema(
    doc: dict[str, Any],
    path: str,
    method: str,
    status_code: int,
) -> dict[str, Any]:
    response = doc["paths"][path][method.lower()]["responses"][str(status_code)]
    if "$ref" in response:
        response = _resolve_ref(doc, str(response["$ref"]))
    raw_schema = response["content"]["application/json"]["schema"]
    assert isinstance(raw_schema, dict)
    return _resolve_schema(doc, raw_schema)


def _assert_matches_schema(
    doc: dict[str, Any],
    raw_schema: dict[str, Any],
    value: Any,
    location: str = "$",
) -> None:
    schema = _resolve_schema(doc, raw_schema)

    if "anyOf" in schema:
        errors: list[str] = []
        for option in schema["anyOf"]:
            try:
                _assert_matches_schema(doc, option, value, location)
                return
            except AssertionError as exc:
                errors.append(str(exc))
        raise AssertionError(f"{location}: {value!r} matched no anyOf branch: {errors}")

    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        if value is None and "null" in expected_type:
            return
        non_null = [t for t in expected_type if t != "null"]
        if len(non_null) == 1:
            expected_type = non_null[0]
        else:
            for item_type in non_null:
                try:
                    _assert_matches_schema(doc, {**schema, "type": item_type}, value, location)
                    return
                except AssertionError:
                    continue
            raise AssertionError(f"{location}: {value!r} did not match types {expected_type}")

    if expected_type == "null":
        assert value is None, f"{location}: expected null, got {value!r}"
        return

    if expected_type == "string":
        assert isinstance(value, str), f"{location}: expected string, got {type(value).__name__}"
        if "enum" in schema:
            assert value in schema["enum"], f"{location}: {value!r} not in enum {schema['enum']}"
        if schema.get("format") == "uuid":
            uuid.UUID(value)
        elif schema.get("format") == "date-time":
            parsed = datetime.fromisoformat(value)
            assert parsed.tzinfo is not None, f"{location}: date-time missing timezone: {value!r}"
        if "minLength" in schema:
            assert len(value) >= schema["minLength"], f"{location}: shorter than minLength"
        if "maxLength" in schema:
            assert len(value) <= schema["maxLength"], f"{location}: longer than maxLength"
        return

    if expected_type == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), (
            f"{location}: expected integer, got {value!r}"
        )
        if "minimum" in schema:
            assert value >= schema["minimum"], f"{location}: {value} < {schema['minimum']}"
        if "maximum" in schema:
            assert value <= schema["maximum"], f"{location}: {value} > {schema['maximum']}"
        return

    if expected_type == "boolean":
        assert isinstance(value, bool), f"{location}: expected boolean, got {value!r}"
        return

    if expected_type == "array":
        assert isinstance(value, list), f"{location}: expected array, got {type(value).__name__}"
        if "minItems" in schema:
            assert len(value) >= schema["minItems"], f"{location}: fewer than minItems"
        if "maxItems" in schema:
            assert len(value) <= schema["maxItems"], f"{location}: more than maxItems"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                _assert_matches_schema(doc, item_schema, item, f"{location}[{idx}]")
        return

    if expected_type == "object":
        assert isinstance(value, dict), f"{location}: expected object, got {type(value).__name__}"
        props = schema.get("properties", {})
        required = schema.get("required", [])
        for key in required:
            assert key in value, f"{location}: missing required key {key!r}"
        extra = set(value.keys()) - set(props.keys())
        assert not extra, f"{location}: unexpected keys {sorted(extra)}"
        for key, prop_schema in props.items():
            if key in value:
                _assert_matches_schema(doc, prop_schema, value[key], f"{location}.{key}")
        return

    raise AssertionError(f"{location}: unsupported schema {schema!r}")


# ---------------------------------------------------------------------------
# Local HTTP bridge and stub server helpers
# ---------------------------------------------------------------------------


class _CoreApiBridge:
    """Expose a real FastAPI core API app over localhost HTTP and record requests."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._client = TestClient(app, raise_server_exceptions=False)
        self._lock = threading.Lock()
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, auth_header))
                headers: dict[str, str] = {}
                if auth_header is not None:
                    headers["Authorization"] = auth_header
                content_type = self.headers.get("Content-Type")
                if content_type is not None:
                    headers["Content-Type"] = content_type
                response = outer._client.request(
                    self.command,
                    self.path,
                    content=body or None,
                    headers=headers,
                )
                resp_body = response.content
                self.send_response(response.status_code)
                if response.status_code != 204:
                    resp_content_type = response.headers.get("content-type")
                    if resp_content_type:
                        self.send_header("Content-Type", resp_content_type)
                    self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                if response.status_code != 204 and resp_body:
                    self.wfile.write(resp_body)

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

            def do_PUT(self) -> None:
                self._handle()

            def do_DELETE(self) -> None:
                self._handle()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, str | None]]:
        with self._lock:
            return list(self._requests)

    def reset_requests(self) -> None:
        with self._lock:
            self._requests.clear()

    def start(self) -> None:
        self._client.__enter__()
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)
        self._client.__exit__(None, None, None)


class _StubCoreApiServer:
    """Stub HTTP server returning configured responses with internal upstream headers."""

    def __init__(
        self,
        handler_fn: Callable[
            [str, str, bytes, str | None],
            tuple[int, bytes, dict[str, str]],
        ],
    ) -> None:
        self._handler_fn = handler_fn
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stall = False
        self._requests: list[tuple[str, str, str | None]] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length else b""
                auth_header = self.headers.get("Authorization")
                with outer._lock:
                    outer._requests.append((self.command, self.path, auth_header))
                    stall = outer._stall
                if stall:
                    outer._stop_event.wait(timeout=10.0)
                    return
                status, body, extra_headers = outer._handler_fn(
                    self.command,
                    self.path,
                    raw_body,
                    auth_header,
                )
                self.send_response(status)
                for key, value in extra_headers.items():
                    self.send_header(key, value)
                if status != 204:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if status != 204 and body:
                    self.wfile.write(body)

            def do_GET(self) -> None:
                self._handle()

            def do_POST(self) -> None:
                self._handle()

            def do_PUT(self) -> None:
                self._handle()

            def do_DELETE(self) -> None:
                self._handle()

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{int(self._server.server_address[1])}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def requests(self) -> list[tuple[str, str, str | None]]:
        with self._lock:
            return list(self._requests)

    def reset_requests(self) -> None:
        with self._lock:
            self._requests.clear()

    def set_stall(self, stall: bool) -> None:
        with self._lock:
            self._stall = stall

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


@contextmanager
def _core_api_bridge(
    *,
    database_url: URL,
    auth_url: str,
    db_engine: Engine | None = None,
    recipe_generator_factory: Callable[[ApiSettings], RecipeGenerator] | None = None,
) -> Iterator[_CoreApiBridge]:
    api_app = create_api_app(
        settings=ApiSettings(
            database=DatabaseSettings(url=database_url),
            gemini_api_key="",
            auth_url=auth_url,
        ),
        recipe_generator_factory=recipe_generator_factory,
        db_engine=db_engine,
    )
    bridge = _CoreApiBridge(api_app)
    bridge.start()
    try:
        yield bridge
    finally:
        bridge.stop()


@contextmanager
def _stub_core_api(
    handler_fn: Callable[[str, str, bytes, str | None], tuple[int, bytes, dict[str, str]]],
) -> Iterator[_StubCoreApiServer]:
    server = _StubCoreApiServer(handler_fn)
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _make_bff_settings(
    *,
    redis_url: str,
    api_url: str,
    auth_url: str,
    api_timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    cookie_secure: bool = False,
) -> BffSettings:
    return BffSettings(
        redis_url=redis_url,
        api_url=api_url,
        auth_url=auth_url,
        api_timeout_seconds=api_timeout_seconds,
        cookie_secure=cookie_secure,
    )


def _parse_set_cookie(header: str) -> tuple[str, str, dict[str, str | bool]]:
    parts = [part.strip() for part in header.split(";")]
    name, value = parts[0].split("=", 1)
    attrs: dict[str, str | bool] = {}
    for attr in parts[1:]:
        if "=" in attr:
            k, v = attr.split("=", 1)
            attrs[k.strip().lower()] = v.strip()
        else:
            attrs[attr.strip().lower()] = True
    return name, value, attrs


def _register_session(client: TestClient, tokens: list[str]) -> tuple[str, dict[str, str]]:
    email = f"recipes-{uuid.uuid4().hex}@example.com"
    res = client.post(
        "/bff/auth/register",
        json={"email": email, "password": "ValidPassword123!"},
    )
    assert res.status_code == 201, res.text
    _name, token, _attrs = _parse_set_cookie(res.headers.get_list("set-cookie")[0])
    tokens.append(token)
    user = res.json()
    return token, {"id": str(user["id"]), "email": str(user["email"])}


def _cookie_headers(token: str) -> dict[str, str]:
    return {"Cookie": f"session={token}"}


def _mutate_session(
    raw_redis: redis.Redis,
    token: str,
    *,
    access_token: str | None = None,
    expires_at: datetime | None = None,
) -> SessionData:
    key = session_key(token)
    raw = raw_redis.get(key)
    assert isinstance(raw, str)
    current = SessionData.from_json(raw)
    updated = SessionData(
        user=current.user,
        access_token=current.access_token if access_token is None else access_token,
        refresh_token=current.refresh_token,
        access_token_expires_at=(
            current.access_token_expires_at if expires_at is None else expires_at
        ),
    )
    assert raw_redis.set(key, updated.to_json(), xx=True, keepttl=True) is True
    return updated


def _read_session(raw_redis: redis.Redis, token: str) -> SessionData | None:
    raw = raw_redis.get(session_key(token))
    return SessionData.from_json(raw) if isinstance(raw, str) else None


def _assert_no_internal_headers(headers: Any) -> None:
    for header_name in _INTERNAL_HEADERS:
        assert header_name.lower() not in {k.lower() for k in headers}, header_name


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


# ---------------------------------------------------------------------------
# Signed-in end-to-end tests of all 5 BFF operations vs real stack + contract
# ---------------------------------------------------------------------------


def test_ac_rec_12_signed_in_five_operations_match_contract_end_to_end(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-REC-12, REC-16: all five signed-in BFF recipe operations match bff.openapi.yaml."""
    _raw_redis, tokens = redis_cleanup
    contract = _load_bff_contract()

    with _core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
    ) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            headers = _cookie_headers(token)

            # 1. Generate recipes (saves nothing).
            gen_res = client.post(
                "/bff/recipes/generate",
                headers=headers,
                json={"ingredients": ["tomato", "cheese", "bread"]},
            )
            assert gen_res.status_code == 200, gen_res.text
            gen_body = gen_res.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes/generate", "post", 200),
                gen_body,
            )
            assert 1 <= len(gen_body["recipes"]) <= 3

            # List confirms nothing was saved by generate.
            empty_list = client.get("/bff/recipes", headers=headers)
            assert empty_list.status_code == 200, empty_list.text
            empty_body = empty_list.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes", "get", 200),
                empty_body,
            )
            assert empty_body == {"items": [], "page": 1, "page_size": 20, "total": 0}

            # 2. Save a recipe (201).
            save_res = client.post(
                "/bff/recipes",
                headers=headers,
                json=_SAMPLE_RECIPE_PAYLOAD,
            )
            assert save_res.status_code == 201, save_res.text
            saved = save_res.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes", "post", 201),
                saved,
            )
            assert saved["title"] == _SAMPLE_RECIPE_PAYLOAD["title"]
            assert saved["rating"] is None
            recipe_id = saved["id"]

            # 3. List recipes (default and explicit page/page_size).
            list_res = client.get(
                "/bff/recipes",
                headers=headers,
                params={"page": 1, "page_size": 5},
            )
            assert list_res.status_code == 200, list_res.text
            list_body = list_res.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes", "get", 200),
                list_body,
            )
            assert list_body["total"] == 1
            assert list_body["page"] == 1
            assert list_body["page_size"] == 5
            assert [item["id"] for item in list_body["items"]] == [recipe_id]

            # 4. Get single recipe.
            get_res = client.get(f"/bff/recipes/{recipe_id}", headers=headers)
            assert get_res.status_code == 200, get_res.text
            get_body = get_res.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes/{recipe_id}", "get", 200),
                get_body,
            )
            assert get_body == saved

            # 5. Delete recipe (204, empty body).
            del_res = client.delete(f"/bff/recipes/{recipe_id}", headers=headers)
            assert del_res.status_code == 204, del_res.text
            assert del_res.content == b""

            # Reading after delete returns 404 matching Error schema.
            missing_res = client.get(f"/bff/recipes/{recipe_id}", headers=headers)
            assert missing_res.status_code == 404, missing_res.text
            missing_body = missing_res.json()
            _assert_matches_schema(
                contract,
                _get_response_schema(contract, "/bff/recipes/{recipe_id}", "get", 404),
                missing_body,
            )
            assert missing_body["code"] == "not_found"


# ---------------------------------------------------------------------------
# AC-REC-12 pass-through of error statuses, bodies, 204, and header stripping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "json_body", "status", "payload"),
    [
        (
            "POST",
            "/bff/recipes/generate",
            {"ingredients": ["tomato"]},
            422,
            {
                "code": "validation_error",
                "message": "Some fields need your attention.",
                "fields": [{"field": "ingredients", "message": "Invalid value."}],
            },
        ),
        (
            "POST",
            "/bff/recipes/generate",
            {"ingredients": ["tomato"]},
            502,
            {"code": "ai_invalid_response", "message": "Unusable answer.", "fields": []},
        ),
        (
            "POST",
            "/bff/recipes/generate",
            {"ingredients": ["tomato"]},
            503,
            {"code": "ai_unavailable", "message": "Recipe service down.", "fields": []},
        ),
        (
            "POST",
            "/bff/recipes/generate",
            {"ingredients": ["tomato"]},
            504,
            {"code": "ai_timeout", "message": "Timed out.", "fields": []},
        ),
        (
            "GET",
            f"/bff/recipes/{uuid.uuid4()}",
            None,
            404,
            {"code": "not_found", "message": "Recipe not found.", "fields": []},
        ),
        (
            "DELETE",
            f"/bff/recipes/{uuid.uuid4()}",
            None,
            404,
            {"code": "not_found", "message": "Recipe not found.", "fields": []},
        ),
        (
            "DELETE",
            f"/bff/recipes/{uuid.uuid4()}",
            None,
            409,
            {"code": "recipe_in_use", "message": "Recipe is used in a meal plan.", "fields": []},
        ),
    ],
)
def test_ac_rec_12_passes_through_status_body_and_strips_internal_headers(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    status: int,
    payload: dict[str, Any],
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-REC-12, GEN-13: error status/body pass through unchanged; internal headers stripped."""
    _raw_redis, tokens = redis_cleanup

    def handler(
        _m: str,
        _p: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        return (status, json.dumps(payload).encode("utf-8"), dict(_INTERNAL_HEADERS))

    with _stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            res = client.request(method, path, headers=_cookie_headers(token), json=json_body)

    assert res.status_code == status, res.text
    assert res.json() == payload
    _assert_no_internal_headers(res.headers)


def test_ac_rec_12_strips_internal_headers_on_200_201_and_204(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """AC-REC-12, REC-16: success 200/201/204 responses strip internal upstream headers."""
    _raw_redis, tokens = redis_cleanup
    recipe_id = str(uuid.uuid4())
    recipe_obj = {
        "id": recipe_id,
        **_SAMPLE_RECIPE_PAYLOAD,
        "inspired_by": [],
        "rating": None,
        "created_at": "2026-01-01T12:00:00Z",
    }

    def handler(
        method: str,
        req_path: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        if method == "POST" and req_path == "/api/recipes":
            return (201, json.dumps(recipe_obj).encode("utf-8"), dict(_INTERNAL_HEADERS))
        if method == "GET" and req_path == f"/api/recipes/{recipe_id}":
            return (200, json.dumps(recipe_obj).encode("utf-8"), dict(_INTERNAL_HEADERS))
        if method == "DELETE" and req_path == f"/api/recipes/{recipe_id}":
            return (204, b"", dict(_INTERNAL_HEADERS))
        return (404, b'{"code":"not_found","message":"Not found.","fields":[]}', {})

    with _stub_core_api(handler) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            headers = _cookie_headers(token)

            save_res = client.post("/bff/recipes", headers=headers, json=_SAMPLE_RECIPE_PAYLOAD)
            assert save_res.status_code == 201
            assert save_res.json() == recipe_obj
            _assert_no_internal_headers(save_res.headers)

            get_res = client.get(f"/bff/recipes/{recipe_id}", headers=headers)
            assert get_res.status_code == 200
            assert get_res.json() == recipe_obj
            _assert_no_internal_headers(get_res.headers)

            del_res = client.delete(f"/bff/recipes/{recipe_id}", headers=headers)
            assert del_res.status_code == 204
            assert del_res.content == b""
            _assert_no_internal_headers(del_res.headers)


# ---------------------------------------------------------------------------
# GEN-13 & SET-07 unreachable / stalling core API and timeout settings
# ---------------------------------------------------------------------------


def test_gen_13_unreachable_or_stalling_core_api_returns_503(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """GEN-13, SET-07: unreachable or timed-out core API returns 503 service_unavailable."""
    _raw_redis, tokens = redis_cleanup
    closed_port = get_closed_local_port()

    down_app = create_bff_app(
        settings=_make_bff_settings(
            redis_url=test_redis_url,
            api_url=f"http://127.0.0.1:{closed_port}",
            auth_url=test_auth_url,
            api_timeout_seconds=0.25,
        )
    )
    with TestClient(down_app) as client:
        token, _user = _register_session(client, tokens)
        res_down = client.post(
            "/bff/recipes/generate",
            headers=_cookie_headers(token),
            json={"ingredients": ["tomato"]},
        )
    assert res_down.status_code == 503
    assert res_down.json() == {
        "code": "service_unavailable",
        "message": SERVICE_UNAVAILABLE_MESSAGE,
        "fields": [],
    }

    def noop(
        _m: str,
        _p: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        return (200, b"{}", {})

    with _stub_core_api(noop) as stub_api:
        stub_api.set_stall(True)
        stall_app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
                api_timeout_seconds=0.25,
            )
        )
        with TestClient(stall_app) as client:
            start = time.monotonic()
            res_stall = client.get("/bff/recipes", headers=_cookie_headers(token))
            assert time.monotonic() - start < 1.5
    assert res_stall.status_code == 503
    assert res_stall.json() == {
        "code": "service_unavailable",
        "message": SERVICE_UNAVAILABLE_MESSAGE,
        "fields": [],
    }


def test_set_07_timeout_limits_stay_60_100_120() -> None:
    """SET-07: Gemini 60s, BFF to core API 100s, nginx 120s."""
    assert TOTAL_TIMEOUT_SECONDS == 60.0
    assert DEFAULT_API_TIMEOUT_SECONDS == 100.0
    nginx_conf = NGINX_CONF_PATH.read_text(encoding="utf-8")
    assert len(re.findall(r"proxy_read_timeout\s+120s;", nginx_conf)) == 2
    assert len(re.findall(r"proxy_send_timeout\s+120s;", nginx_conf)) == 2


# ---------------------------------------------------------------------------
# Non-blocking generation test
# ---------------------------------------------------------------------------


class _BlockingGenerator:
    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        self._started = started
        self._release = release

    async def generate_recipes(
        self,
        request: GenerateRecipesRequest | MealRecipeRequest,
        inspiration: Sequence[SourceRecipe] = (),
    ) -> list[RecipeContent]:
        _ = inspiration
        self._started.set()
        while not self._release.is_set():
            await asyncio.sleep(0.01)
        return [
            RecipeContent(
                title="Unblocked Tomato Pasta",
                instructions="Boil pasta.\nAdd tomato sauce.",
                ingredients=[Ingredient(name="tomato", quantity="2")],
                dietary_tags=list(request.dietary_preferences),
                servings=request.servings,
                total_minutes=15,
            )
        ]

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        _ = request
        raise NotImplementedError


def test_waiting_generation_does_not_block_health_or_bootstrap(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """REC-16: a waiting generation must not block BFF health, bootstrap, or core API health."""
    _raw_redis, tokens = redis_cleanup
    started = threading.Event()
    release = threading.Event()

    def make_generator(_settings: ApiSettings) -> RecipeGenerator:
        return _BlockingGenerator(started, release)

    with _core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
        recipe_generator_factory=make_generator,
    ) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, user = _register_session(client, tokens)
            headers = _cookie_headers(token)
            gen_result: dict[str, Any] = {}

            def run_generate() -> None:
                res = client.post(
                    "/bff/recipes/generate",
                    headers=headers,
                    json={"ingredients": ["tomato"]},
                )
                gen_result["status"] = res.status_code
                gen_result["body"] = res.json()

            worker = threading.Thread(target=run_generate, daemon=True)
            worker.start()
            try:
                assert started.wait(timeout=5.0), "Generation did not start in time."

                health_res = client.get("/bff/health")
                assert health_res.status_code == 200, health_res.text

                boot_res = client.get("/bff/bootstrap", headers=headers)
                assert boot_res.status_code == 200, boot_res.text
                assert boot_res.json()["user"] == user

                api_health_res = core_api._client.get("/api/health")
                assert api_health_res.status_code == 200, api_health_res.text
            finally:
                release.set()
                worker.join(timeout=5.0)

    assert not worker.is_alive()
    assert gen_result["status"] == 200
    assert gen_result["body"]["recipes"][0]["title"] == "Unblocked Tomato Pasta"


# ---------------------------------------------------------------------------
# BFF-08 token renewal & 401 handling on recipe operations
# ---------------------------------------------------------------------------


def test_bff_08_proactive_and_reactive_renewal_on_recipe_operations(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: proactive (<30s) and reactive (core API 401) renewals succeed silently."""
    raw_redis, tokens = redis_cleanup

    with _core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
    ) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            headers = _cookie_headers(token)
            initial = _read_session(raw_redis, token)
            assert initial is not None

            # Proactive renewal (<30s left).
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(seconds=10))
            list_res = client.get("/bff/recipes", headers=headers)
            assert list_res.status_code == 200, list_res.text
            after_proactive = _read_session(raw_redis, token)
            assert after_proactive is not None
            assert after_proactive.access_token != initial.access_token

            # Reactive renewal when core API rejects token with 401.
            _mutate_session(
                raw_redis,
                token,
                access_token="stale-bad-token",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
            gen_res = client.post(
                "/bff/recipes/generate",
                headers=headers,
                json={"ingredients": ["tomato"]},
            )
            assert gen_res.status_code == 200, gen_res.text
            after_reactive = _read_session(raw_redis, token)
            assert after_reactive is not None
            assert after_reactive.access_token != "stale-bad-token"
            assert after_reactive.access_token != after_proactive.access_token


def test_bff_08_revoked_session_clears_cookie_and_hides_raw_core_401(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-08: refused refresh deletes session, clears cookie, and returns BFF 401."""
    raw_redis, tokens = redis_cleanup

    def raw_401_core(
        _m: str,
        req_path: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        if req_path == "/api/config":
            return (200, b'{"sample_mode":true}', {})
        return (
            401,
            json.dumps(
                {
                    "code": "not_authenticated",
                    "message": "raw-core-api-401-detail",
                    "fields": [],
                }
            ).encode("utf-8"),
            {"WWW-Authenticate": "Bearer", "X-Internal-Secret": "leak"},
        )

    _ = (db_engine, test_database_url)
    with _stub_core_api(raw_401_core) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            session = _read_session(raw_redis, token)
            assert session is not None
            with AuthClient(test_auth_url) as auth_client:
                logout_res = auth_client.post(
                    "/logout",
                    params={"scope": "local"},
                    access_token=session.access_token,
                )
            assert logout_res.status_code == 204
            _mutate_session(raw_redis, token, expires_at=datetime.now(UTC) + timedelta(minutes=5))

            res = client.get("/bff/recipes", headers=_cookie_headers(token))

    assert res.status_code == 401, res.text
    assert res.json() == {
        "code": "not_authenticated",
        "message": "Authentication required.",
        "fields": [],
    }
    assert "raw-core-api-401-detail" not in res.text
    _assert_no_internal_headers(res.headers)
    set_cookies = res.headers.get_list("set-cookie")
    assert len(set_cookies) == 1
    name, value, attrs = _parse_set_cookie(set_cookies[0])
    assert name == "session"
    assert value in {"", '""'}
    assert attrs.get("max-age") == "0"
    assert raw_redis.exists(session_key(token)) == 0


# ---------------------------------------------------------------------------
# BFF-11 Origin check on mutating recipe endpoints
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/bff/recipes/generate", {"ingredients": ["tomato"]}),
        ("POST", "/bff/recipes", _SAMPLE_RECIPE_PAYLOAD),
        ("DELETE", f"/bff/recipes/{uuid.uuid4()}", None),
    ],
)
def test_bff_11_origin_check_blocks_cross_site_recipe_mutations(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: cross-site Origin gets 403 origin_mismatch without calling Core API."""
    _raw_redis, tokens = redis_cleanup

    def ok_core(
        _m: str,
        _p: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        return (204, b"", {})

    with _stub_core_api(ok_core) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            stub_api.reset_requests()

            res = client.request(
                method,
                path,
                headers={**_cookie_headers(token), "Origin": "http://evil.example"},
                json=json_body,
            )

    assert res.status_code == 403, res.text
    assert res.json() == {
        "code": "origin_mismatch",
        "message": "Cross-site request blocked.",
        "fields": [],
    }
    assert stub_api.requests == []


def test_bff_11_matching_origin_and_no_origin_allowed(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """BFF-11: matching Origin or omitted Origin is allowed on recipe mutations."""
    _raw_redis, tokens = redis_cleanup
    with _core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
    ) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app, base_url="http://localhost:8080") as client:
            token, _user = _register_session(client, tokens)
            matching = client.post(
                "/bff/recipes",
                headers={**_cookie_headers(token), "Origin": "http://localhost:8080"},
                json=_SAMPLE_RECIPE_PAYLOAD,
            )
            assert matching.status_code == 201, matching.text
            recipe_id = matching.json()["id"]

            no_origin = client.delete(
                f"/bff/recipes/{recipe_id}",
                headers=_cookie_headers(token),
            )
            assert no_origin.status_code == 204, no_origin.text


# ---------------------------------------------------------------------------
# Shared validation & UUID path check (same 422 as core API, no upstream call)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/bff/recipes/generate", {"ingredients": [], "dietary_preferences": []}),
        ("POST", "/bff/recipes/generate", {"ingredients": [f"item{i}" for i in range(31)]}),
        ("POST", "/bff/recipes/generate", {"dietary_preferences": ["unknown_diet"]}),
        ("POST", "/bff/recipes/generate", {"ingredients": ["tomato"], "servings": 0}),
        ("POST", "/bff/recipes/generate", {"ingredients": ["tom\x00ato"]}),
        ("POST", "/bff/recipes", {**_SAMPLE_RECIPE_PAYLOAD, "title": "   "}),
        ("POST", "/bff/recipes", {**_SAMPLE_RECIPE_PAYLOAD, "title": "Bad\x00title"}),
        ("GET", "/bff/recipes?page=0", None),
        ("GET", "/bff/recipes?page_size=101", None),
        ("GET", "/bff/recipes/not-a-uuid", None),
        ("DELETE", "/bff/recipes/not-a-uuid", None),
    ],
)
def test_rec_16_shared_validation_returns_422_without_calling_core_api(
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """REC-16: BFF validates app.shared schemas and UUID path params before calling core API."""
    _raw_redis, tokens = redis_cleanup

    def fail_if_called(
        _m: str,
        _p: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        return (500, b'{"code":"internal_error","message":"Should not be called.","fields":[]}', {})

    with _stub_core_api(fail_if_called) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            stub_api.reset_requests()
            res = client.request(method, path, headers=_cookie_headers(token), json=json_body)

    assert res.status_code == 422, (method, path, res.text)
    body = res.json()
    assert body["code"] == "validation_error"
    assert isinstance(body["fields"], list) and len(body["fields"]) >= 1
    assert stub_api.requests == []


def test_rec_16_traversal_like_recipe_id_never_calls_core_api(
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """REC-16: encoded traversal in recipe_id never hits the core API."""
    _raw_redis, tokens = redis_cleanup

    def fail_if_called(
        _m: str,
        _p: str,
        _b: bytes,
        _auth: str | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        return (500, b'{"code":"internal_error","message":"Should not be called.","fields":[]}', {})

    with _stub_core_api(fail_if_called) as stub_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=stub_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            stub_api.reset_requests()
            res = client.get("/bff/recipes/..%2Fme", headers=_cookie_headers(token))

    assert res.status_code in {404, 422}, res.text
    assert stub_api.requests == []


def test_rec_16_bff_422_matches_core_api_422_exactly(
    db_engine: Engine,
    test_database_url: URL,
    test_redis_url: str,
    test_auth_url: str,
    redis_cleanup: tuple[redis.Redis, list[str]],
) -> None:
    """REC-16: BFF and core API return identical 422 bodies for the same bad input."""
    _raw_redis, tokens = redis_cleanup
    cases: list[tuple[str, str, str, dict[str, Any] | None]] = [
        ("POST", "/bff/recipes/generate", "/api/recipes/generate", {"ingredients": []}),
        ("POST", "/bff/recipes", "/api/recipes", {**_SAMPLE_RECIPE_PAYLOAD, "title": "   "}),
        ("GET", "/bff/recipes/not-a-uuid", "/api/recipes/not-a-uuid", None),
    ]
    with _core_api_bridge(
        database_url=test_database_url,
        auth_url=test_auth_url,
        db_engine=db_engine,
    ) as core_api:
        app = create_bff_app(
            settings=_make_bff_settings(
                redis_url=test_redis_url,
                api_url=core_api.url,
                auth_url=test_auth_url,
            )
        )
        with TestClient(app) as client:
            token, _user = _register_session(client, tokens)
            raw_redis = redis_cleanup[0]
            stored = _read_session(raw_redis, token)
            assert stored is not None

            for method, bff_path, api_path, payload in cases:
                bff_res = client.request(
                    method,
                    bff_path,
                    headers=_cookie_headers(token),
                    json=payload,
                )
                api_res = core_api._client.request(
                    method,
                    api_path,
                    headers={"Authorization": f"Bearer {stored.access_token}"},
                    json=payload,
                )
                assert bff_res.status_code == 422
                assert api_res.status_code == 422
                assert bff_res.json() == api_res.json()
