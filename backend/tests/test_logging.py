import json
import logging
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from google.genai import types
from jwt.algorithms import ECAlgorithm
from sqlalchemy.engine import URL

from app.ai.gemini import GeminiRecipeGenerator
from app.api.main import create_app
from app.api.settings import ApiSettings
from app.db.settings import DatabaseSettings
from app.shared.logging import configure_app_logging
from tests.helpers import fake_jwks_server, valid_claims

BACKEND_DIR = Path(__file__).resolve().parents[1]


class _TestKey:
    def __init__(self, kid: str = "log-key-1") -> None:
        self.kid = kid
        self.private_key = ec.generate_private_key(ec.SECP256R1())

    def public_jwk(self) -> dict[str, Any]:
        raw = json.loads(ECAlgorithm.to_jwk(self.private_key.public_key()))
        assert isinstance(raw, dict)
        return {**raw, "kid": self.kid, "alg": "ES256", "use": "sig", "key_ops": ["verify"]}

    def bearer_header(self) -> dict[str, str]:
        token = jwt.encode(
            valid_claims(sub=str(uuid.uuid4()), email="log@example.com"),
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid},
        )
        return {"Authorization": f"Bearer {token}"}


@contextmanager
def _fake_gemini_server() -> Iterator[str]:
    recipe_payload = json.dumps(
        {
            "recipes": [
                {
                    "title": "Tomato Toast",
                    "instructions": "Toast bread and add tomato.",
                    "ingredients": [{"name": "tomato", "quantity": "1"}],
                    "servings": 2,
                    "total_minutes": 5,
                }
            ]
        }
    )

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            resp = json.dumps(
                {
                    "id": "int-log-1",
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": recipe_payload}],
                        }
                    ],
                    "usage": {
                        "total_input_tokens": 10,
                        "total_output_tokens": 20,
                        "total_thought_tokens": 5,
                        "total_tokens": 35,
                    },
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{int(server.server_address[1])}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_configure_app_logging_enables_info_for_app_only_and_is_idempotent(
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """REC-09: app loggers emit INFO once to stderr; root and libraries stay at WARNING."""
    app_logger = configure_app_logging()
    handler_count_first = len(app_logger.handlers)
    configure_app_logging()
    assert len(app_logger.handlers) == handler_count_first

    assert logging.getLogger("app").isEnabledFor(logging.INFO) is True
    assert logging.getLogger("app.ai.gemini").isEnabledFor(logging.INFO) is True
    assert logging.getLogger().level == logging.WARNING
    for lib_name in ("httpx2", "httpcore2", "google", "google.genai", "google_genai"):
        assert logging.getLogger(lib_name).isEnabledFor(logging.INFO) is False

    test_logger = logging.getLogger("app.ai.gemini")
    with caplog.at_level(logging.INFO, logger="app.ai.gemini"):
        test_logger.info("hello-once")

    captured = capsys.readouterr()
    lines = [line for line in captured.err.splitlines() if "hello-once" in line]
    assert len(lines) == 1
    assert "INFO" in lines[0]
    assert "app.ai.gemini" in lines[0]
    assert any(r.getMessage() == "hello-once" for r in caplog.records)


def test_gemini_call_through_api_app_logs_once_without_http_library_noise(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REC-09: a Gemini call through the real core API writes one line and no library logs."""
    configure_app_logging()
    key = _TestKey()
    db_url = URL.create(
        drivername="postgresql+psycopg",
        username="app",
        password="unused-in-log-test",
        host="127.0.0.1",
        port=55432,
        database="meal_planner_test",
    )

    with fake_jwks_server([key.public_jwk()]) as jwks, _fake_gemini_server() as gemini_url:
        settings = ApiSettings(
            database=DatabaseSettings(url=db_url),
            gemini_api_key="FAKE-KEY-LOG-TEST",
            gemini_model="test-model",
            auth_url=jwks.url,
        )
        app = create_app(
            settings=settings,
            recipe_generator_factory=lambda s: GeminiRecipeGenerator(
                api_key=s.gemini_api_key,
                model=s.gemini_model,
                http_options=types.HttpOptions(base_url=gemini_url),
            ),
        )
        with TestClient(app) as client:
            response = client.post(
                "/api/recipes/generate",
                headers=key.bearer_header(),
                json={"ingredients": ["tomato"]},
            )

    assert response.status_code == 200
    captured = capsys.readouterr()
    err_lines = captured.err.splitlines()
    gemini_lines = [line for line in err_lines if "Gemini call" in line]
    assert len(gemini_lines) == 1
    line = gemini_lines[0]
    assert "INFO" in line
    assert "app.ai.gemini" in line
    assert "model=test-model" in line
    assert "duration_ms=" in line
    assert "total_tokens=35" in line
    assert "outcome=ok" in line
    for noisy in ("httpx2", "httpcore2", "google.genai", "google_genai", "FAKE-KEY-LOG-TEST"):
        assert noisy not in captured.err


@pytest.mark.parametrize("module_name", ["app.api.main", "app.bff.main", "app.worker.jobs"])
def test_uvicorn_app_modules_configure_app_logging_on_import(module_name: str) -> None:
    """REC-09: importing app.api.main or app.bff.main enables INFO on app loggers only."""
    script = (
        f"import logging, {module_name}; "
        "assert logging.getLogger('app').isEnabledFor(logging.INFO); "
        "assert logging.getLogger('app.ai.gemini').isEnabledFor(logging.INFO); "
        "assert logging.getLogger().level == logging.WARNING; "
        "assert not logging.getLogger('httpx2').isEnabledFor(logging.INFO); "
        "assert not logging.getLogger('httpcore2').isEnabledFor(logging.INFO); "
        "assert not logging.getLogger('google').isEnabledFor(logging.INFO)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
