"""Shared local MCP server and fake TheMealDB helpers for recipe search tests."""

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import uvicorn

from app.recipe_tools.main import create_app
from app.recipe_tools.settings import RecipeToolsSettings

TEST_KEY = "secret-test-key"

FakeHandler = Callable[[str, dict[str, list[str]]], tuple[int, bytes, dict[str, str], float]]


def recorded_recipe(**changes: object) -> dict[str, object]:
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


def matches(count: int) -> list[dict[str, object]]:
    return [
        {
            "strMeal": f"Chicken dish {n}",
            "strMealThumb": "https://x/y.jpg",
            "idMeal": str(50000 + n),
        }
        for n in range(count)
    ]


class FakeMealDb:
    """Local stand-in for TheMealDB that records requests and serves prepared answers."""

    def __init__(self) -> None:
        self.status = 200
        self.body: bytes = b'{"meals": null}'
        self.headers: dict[str, str] = {}
        self.seconds_per_byte = 0.0
        self.handler: FakeHandler | None = None
        self.paths: list[str] = []
        self._lock = threading.Lock()
        fake = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                with fake._lock:
                    fake.paths.append(self.path)
                    handler = fake.handler
                    default_status = fake.status
                    default_body = fake.body
                    default_headers = dict(fake.headers)
                    default_delay = fake.seconds_per_byte
                if handler is not None:
                    parsed = urlsplit(self.path)
                    status, body, headers, seconds_per_byte = handler(
                        parsed.path, parse_qs(parsed.query)
                    )
                else:
                    status = default_status
                    body = default_body
                    headers = default_headers
                    seconds_per_byte = default_delay
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if not seconds_per_byte:
                        self.wfile.write(body)
                        return
                    for position in range(len(body)):
                        self.wfile.write(body[position : position + 1])
                        self.wfile.flush()
                        time.sleep(seconds_per_byte)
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
def running_recipe_tools_server(settings: RecipeToolsSettings) -> Iterator[str]:
    """Run the real recipe-search MCP server over localhost HTTP for tests."""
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


def json_meal_response(
    meals: Any, *, status: int = 200
) -> tuple[int, bytes, dict[str, str], float]:
    return (status, json.dumps({"meals": meals}).encode(), {}, 0.0)
