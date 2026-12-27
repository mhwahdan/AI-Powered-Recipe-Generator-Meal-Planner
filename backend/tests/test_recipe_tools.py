"""Tests for the MCP server in app/recipe_tools (step 6, MCP-01 to MCP-05).

A real MCP client talks to the real server over HTTP. TheMealDB is replaced by a small local
server with recorded answers, so nothing here calls the internet.
"""

import asyncio
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import uvicorn
from mcp import Client
from mcp.types import CallToolResult, TextContent

from app.recipe_tools.main import create_app
from app.recipe_tools.settings import RecipeToolsSettings, get_recipe_tools_settings

TEST_KEY = "secret-test-key"


def _recorded_recipe(**changes: object) -> dict[str, object]:
    """One lookup answer in TheMealDB's format: 20 numbered slots, blank or null when unused."""
    recipe: dict[str, object] = {
        "idMeal": "52772",
        "strMeal": " Test Chicken Casserole ",
        "strCategory": "Chicken",
        "strTags": "Meat,Casserole",
        "strInstructions": "Heat the oven.\r\nBake the chicken.",
        "strMealThumb": "https://www.themealdb.com/images/test.jpg",
        "strSource": "https://evil.example/recipe",
    }
    for slot in range(1, 21):
        recipe[f"strIngredient{slot}"] = "" if slot <= 15 else None
        recipe[f"strMeasure{slot}"] = " " if slot <= 15 else None
    recipe |= {
        "strIngredient1": "chicken breasts",
        "strMeasure1": "2",
        "strIngredient2": "  ",
        "strMeasure2": "1 cup",
        "strIngredient3": "soy sauce ",
        "strMeasure3": " 3/4 cup ",
        "strIngredient4": "salt",
        "strMeasure4": "",
        "strIngredient16": "rice",
        "strMeasure16": None,
    }
    return recipe | changes


def _matches(count: int) -> list[dict[str, object]]:
    return [
        {
            "strMeal": f"Chicken dish {n}",
            "strMealThumb": "https://x/y.jpg",
            "idMeal": str(50000 + n),
        }
        for n in range(count)
    ]


class FakeMealDb:
    """Local stand-in for TheMealDB that records requests and sends one prepared answer."""

    def __init__(self) -> None:
        self.status = 200
        self.body: bytes = b'{"meals": null}'
        self.headers: dict[str, str] = {}
        self.seconds_per_byte = 0.0
        self.paths: list[str] = []
        fake = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                fake.paths.append(self.path)
                self.send_response(fake.status)
                for name, value in fake.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(fake.body)))
                self.end_headers()
                try:
                    if not fake.seconds_per_byte:
                        self.wfile.write(fake.body)
                        return
                    for position in range(len(fake.body)):
                        self.wfile.write(fake.body[position : position + 1])
                        self.wfile.flush()
                        time.sleep(fake.seconds_per_byte)
                except OSError:
                    return  # The client gave up, which the slow test expects.

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/api/json/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def answer(self, meals: object) -> None:
        self.body = json.dumps({"meals": meals}).encode()

    def query(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.paths[-1]).query)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def _running_server(settings: RecipeToolsSettings) -> Iterator[str]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_config=None))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=10)


@pytest.fixture
def mealdb() -> Iterator[FakeMealDb]:
    fake = FakeMealDb()
    yield fake
    fake.stop()


@pytest.fixture
def server_url(mealdb: FakeMealDb) -> Iterator[str]:
    settings = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=mealdb.url)
    with _running_server(settings) as url:
        yield url


def _call(server_url: str, tool: str, arguments: dict[str, Any]) -> CallToolResult:
    async def run() -> CallToolResult:
        async with Client(f"{server_url}/mcp") as client:
            result = await client.call_tool(tool, arguments)
            assert isinstance(result, CallToolResult)
            return result

    return asyncio.run(run())


def _ok(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert isinstance(result.structured_content, dict)
    return result.structured_content


def _error(result: CallToolResult) -> str:
    assert result.is_error
    return " ".join(item.text for item in result.content if isinstance(item, TextContent))


def test_client_lists_exactly_the_two_tools(server_url: str) -> None:
    """AC-MCP-01, MCP-01: an MCP client finds both tools over Streamable HTTP."""

    async def run() -> dict[str, Any]:
        async with Client(f"{server_url}/mcp") as client:
            return {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}

    tools = asyncio.run(run())
    assert set(tools) == {"search_recipes", "get_recipe"}
    assert tools["search_recipes"]["required"] == ["ingredient"]
    assert tools["get_recipe"]["required"] == ["recipe_id"]


def test_search_returns_at_most_ten_ids_and_titles(server_url: str, mealdb: FakeMealDb) -> None:
    """AC-MCP-01, MCP-02: up to 10 matches, each with an ID and a title only."""
    mealdb.answer(_matches(21))
    recipes = _ok(_call(server_url, "search_recipes", {"ingredient": " chicken "}))["recipes"]
    assert len(recipes) == 10
    assert recipes[0] == {"recipe_id": "50000", "title": "Chicken dish 0"}
    assert mealdb.query() == {"i": ["chicken"]}


def test_get_recipe_skips_blank_slots_and_keeps_missing_measures(
    server_url: str, mealdb: FakeMealDb
) -> None:
    """AC-MCP-01, MCP-03: a full recipe with blank slots and missing measures."""
    mealdb.answer([_recorded_recipe()])
    recipe = _ok(_call(server_url, "get_recipe", {"recipe_id": "52772"}))["recipe"]
    assert recipe == {
        "recipe_id": "52772",
        "title": "Test Chicken Casserole",
        "ingredients": [
            {"name": "chicken breasts", "measure": "2"},
            {"name": "soy sauce", "measure": "3/4 cup"},
            {"name": "salt", "measure": None},
            {"name": "rice", "measure": None},
        ],
        "instructions": "Heat the oven.\nBake the chicken.",
        "url": "https://www.themealdb.com/meal/52772",
    }
    assert mealdb.query() == {"i": ["52772"]}


def test_nothing_found_is_an_empty_result(server_url: str) -> None:
    """MCP-04: TheMealDB answers null when it finds nothing. That is not an error."""
    assert _ok(_call(server_url, "search_recipes", {"ingredient": "zzz"})) == {"recipes": []}
    assert _ok(_call(server_url, "get_recipe", {"recipe_id": "999"})) == {"recipe": None}


@pytest.mark.parametrize("ingredient", ["", "   ", "x" * 61, "a\x00b", "a\nb"])
def test_bad_ingredients_are_refused_without_a_call(
    server_url: str, mealdb: FakeMealDb, ingredient: str
) -> None:
    """MCP-02: an ingredient has 1 to 60 characters and no control characters."""
    _error(_call(server_url, "search_recipes", {"ingredient": ingredient}))
    assert mealdb.paths == []


@pytest.mark.parametrize("recipe_id", ["", "12a", "../1", "1&x=2", "1" * 11, "١٢", "12\n"])
def test_bad_recipe_ids_are_refused_without_a_call(
    server_url: str, mealdb: FakeMealDb, recipe_id: str
) -> None:
    """MCP-03: an ID has 1 to 10 plain digits."""
    _error(_call(server_url, "get_recipe", {"recipe_id": recipe_id}))
    assert mealdb.paths == []


def test_ingredient_is_sent_as_an_encoded_parameter(server_url: str, mealdb: FakeMealDb) -> None:
    """MCP-02: special characters can't change the address or add parameters."""
    _ok(_call(server_url, "search_recipes", {"ingredient": "salt&c=Beef#/../é"}))
    assert mealdb.query() == {"i": ["salt&c=Beef#/../é"]}
    assert urlsplit(mealdb.paths[-1]).path.endswith(f"/{TEST_KEY}/filter.php")


def test_untrusted_text_is_cleaned_and_cut(server_url: str, mealdb: FakeMealDb) -> None:
    """MCP-04: every text has a maximum length, no control characters and valid Unicode."""
    mealdb.answer(
        [
            _recorded_recipe(
                strMeal="T\x00\x1b" + "t" * 300,
                strInstructions="Step\t1.\x07\n\ud800" + "i" * 20000,
                strIngredient1="n" * 300,
                strMeasure1="m" * 300,
            )
        ]
    )
    recipe = _ok(_call(server_url, "get_recipe", {"recipe_id": "52772"}))["recipe"]
    assert recipe["title"] == "T" + "t" * 199
    assert recipe["instructions"].startswith("Step 1.\niii")
    assert len(recipe["instructions"]) == 10000
    assert recipe["ingredients"][0] == {"name": "n" * 100, "measure": "m" * 60}


def test_unusable_search_entries_are_skipped(server_url: str, mealdb: FakeMealDb) -> None:
    """MCP-04: one broken entry doesn't hide the usable ones."""
    broken: list[object] = [None, "x", {"idMeal": "../5", "strMeal": "a"}, {"idMeal": "7"}]
    mealdb.answer([*broken, *_matches(1)])
    recipes = _ok(_call(server_url, "search_recipes", {"ingredient": "chicken"}))["recipes"]
    assert [recipe["recipe_id"] for recipe in recipes] == ["50000"]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>busy</html>",
        b"[]",
        b"{}",
        b'{"meals": "Invalid ID"}',
        b'{"meals": [1, 2]}',
        b"[" * 200_000,
        json.dumps({"meals": [_recorded_recipe(idMeal="1")]}).encode(),
        json.dumps({"meals": [_recorded_recipe(strInstructions=None)]}).encode(),
    ],
    ids=["html", "list", "no-key", "text", "numbers", "nested", "other-recipe", "no-steps"],
)
def test_nonsense_is_a_clear_error(server_url: str, mealdb: FakeMealDb, body: bytes) -> None:
    """MCP-04: an answer that fails the checks is never passed on."""
    mealdb.body = body
    message = _error(_call(server_url, "get_recipe", {"recipe_id": "52772"}))
    assert message.endswith("TheMealDB sent an answer that can't be used.")


def test_too_large_answer_is_refused(server_url: str, mealdb: FakeMealDb) -> None:
    """MCP-04: reading stops at 1 MB."""
    mealdb.answer(_matches(1) + [{"padding": "x" * 1_100_000}])
    message = _error(_call(server_url, "search_recipes", {"ingredient": "chicken"}))
    assert message.endswith("TheMealDB sent an answer that can't be used.")


@pytest.mark.parametrize("status", [302, 404, 429, 500])
def test_failures_and_redirects_are_clear_errors(
    server_url: str, mealdb: FakeMealDb, status: int
) -> None:
    """MCP-04: only a 200 counts, and a redirect isn't followed."""
    mealdb.status = status
    mealdb.headers = {"Location": f"{mealdb.url}/elsewhere"}
    message = _error(_call(server_url, "search_recipes", {"ingredient": "chicken"}))
    assert message.endswith("TheMealDB isn't available right now.")
    assert len(mealdb.paths) == 1


def test_slow_answer_stops_after_three_seconds(server_url: str, mealdb: FakeMealDb) -> None:
    """MCP-04: 3 seconds is the limit for the whole call, even if bytes keep arriving."""
    mealdb.answer(_matches(3))
    mealdb.seconds_per_byte = 0.2
    started = time.monotonic()
    message = _error(_call(server_url, "search_recipes", {"ingredient": "chicken"}))
    assert message.endswith("TheMealDB took too long to answer.")
    assert 2.5 < time.monotonic() - started < 4.5


def test_key_and_address_stay_out_of_logs_and_errors(
    mealdb: FakeMealDb, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """MCP-04, MCP-05: neither INFO logs nor errors show the key or the address."""
    caplog.set_level(logging.INFO)
    settings = RecipeToolsSettings(mealdb_api_key=TEST_KEY, mealdb_url=mealdb.url)
    with _running_server(settings) as url:
        mealdb.answer(_matches(1))
        _ok(_call(url, "search_recipes", {"ingredient": "chicken"}))
        mealdb.status = 500
        messages = [_error(_call(url, "search_recipes", {"ingredient": "chicken"}))]
        mealdb.stop()
        messages.append(_error(_call(url, "search_recipes", {"ingredient": "chicken"})))
    captured = capsys.readouterr()
    everything = "\n".join([caplog.text, captured.out, captured.err, repr(settings), *messages])
    assert "app.recipe_tools" in everything
    assert TEST_KEY not in everything
    assert mealdb.url not in everything


def test_key_defaults_to_the_development_key() -> None:
    """MCP-05: MEALDB_API_KEY defaults to 1, also when it is empty."""
    assert get_recipe_tools_settings({}).mealdb_api_key == "1"
    assert get_recipe_tools_settings({"MEALDB_API_KEY": " "}).mealdb_api_key == "1"
    assert get_recipe_tools_settings({"MEALDB_API_KEY": " ab12 "}).mealdb_api_key == "ab12"


def test_invalid_key_is_refused_without_showing_it() -> None:
    """MCP-05: the key is part of the address, so only letters, digits, - and _ are allowed."""
    with pytest.raises(ValueError, match="MEALDB_API_KEY") as caught:
        get_recipe_tools_settings({"MEALDB_API_KEY": "abc/../def"})
    assert "abc" not in str(caught.value)


def test_health_and_unknown_host(server_url: str) -> None:
    """MCP-01: the health check answers, and the MCP address refuses unknown host names."""
    with urllib.request.urlopen(f"{server_url}/health", timeout=5) as response:
        assert json.load(response) == {"status": "ok"}
    request = urllib.request.Request(
        f"{server_url}/mcp",
        data=b"{}",
        headers={"Host": "evil.example", "Content-Type": "application/json"},
    )
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request, timeout=5)
    assert caught.value.code == 421
