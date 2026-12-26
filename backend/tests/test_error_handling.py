from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator

from app.api.auth import require_access_token
from app.api.main import create_app as create_api_app
from app.bff.main import create_app as create_bff_app
from app.bff.renewal import require_session

APPS: list[tuple[str, str, Callable[[], FastAPI]]] = [
    ("api", "/api", create_api_app),
    ("bff", "/bff", create_bff_app),
]


def _assert_error_shape(body: Any, *, code: str) -> None:
    assert isinstance(body, dict)
    assert set(body.keys()) == {"code", "message", "fields"}
    assert body["code"] == code
    assert isinstance(body["message"], str)
    assert body["message"].strip() != ""
    assert isinstance(body["fields"], list)


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_unknown_path_returns_error_shape(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """AC-SET-06, GEN-04: unknown paths return 404 with the Error shape."""
    client = TestClient(factory())

    response = client.get(f"{prefix}/unknown-path")

    assert response.status_code == 404, name
    body = response.json()
    _assert_error_shape(body, code="not_found")
    assert body["fields"] == []


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_wrong_method_returns_error_shape(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """AC-SET-06, GEN-04: wrong HTTP methods return 405 with the Error shape."""
    client = TestClient(factory())

    response = client.post(f"{prefix}/docs")

    assert response.status_code == 405, name
    body = response.json()
    _assert_error_shape(body, code="method_not_allowed")
    assert body["fields"] == []


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_unexpected_exception_returns_internal_error_without_details(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """AC-SET-06, GEN-04: unexpected exceptions return 500 without leaking internals."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.get(f"{prefix}/__test-boom")
    def boom() -> dict[str, str]:
        raise RuntimeError("SELECT * FROM auth.users -- secret-leak-123")

    client = TestClient(app, raise_server_exceptions=False)

    response = client.get(f"{prefix}/__test-boom")

    assert response.status_code == 500, name
    text = response.text
    for leaked in ("RuntimeError", "SELECT", "auth.users", "secret-leak-123", "Traceback"):
        assert leaked not in text
    body = response.json()
    _assert_error_shape(body, code="internal_error")
    assert body["fields"] == []


class _NestedItem(BaseModel):
    count: int


class _ValidationPayload(BaseModel):
    password: str
    item: _NestedItem


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_validation_error_returns_field_errors(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04: request validation errors return 422 with dotted field names."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.post(f"{prefix}/__test-validate")
    def validate(payload: _ValidationPayload) -> dict[str, int]:
        return {"count": payload.item.count}

    client = TestClient(app)

    response = client.post(
        f"{prefix}/__test-validate",
        json={"item": {"count": "not-an-int"}},
    )

    assert response.status_code == 422, name
    body = response.json()
    _assert_error_shape(body, code="validation_error")
    field_names = {entry["field"] for entry in body["fields"]}
    assert "password" in field_names
    assert "item.count" in field_names
    for entry in body["fields"]:
        assert set(entry.keys()) == {"field", "message"}
        assert isinstance(entry["message"], str)
        assert entry["message"].strip() != ""
        assert not entry["field"].startswith("body.")
    assert "not-an-int" not in response.text


class _CustomValidatorPayload(BaseModel):
    label: str
    other: str

    @field_validator("label")
    @classmethod
    def _check_label(cls, value: str) -> str:
        if not value or not value[0].isalpha():
            raise ValueError("Must start with a letter.")
        return value

    @field_validator("other")
    @classmethod
    def _check_other(cls, value: str) -> str:
        if value == "empty":
            raise ValueError("")
        return value


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_validation_error_strips_pydantic_value_error_prefix(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04: validation error messages must not start with Pydantic's 'Value error, ' prefix."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.post(f"{prefix}/__test-value-error")
    def validate(payload: _CustomValidatorPayload) -> dict[str, str]:
        return {"label": payload.label}

    client = TestClient(app)

    response = client.post(
        f"{prefix}/__test-value-error",
        json={"label": "123", "other": "empty"},
    )

    assert response.status_code == 422, name
    body = response.json()
    _assert_error_shape(body, code="validation_error")
    by_field = {entry["field"]: entry["message"] for entry in body["fields"]}
    assert by_field["label"] == "Must start with a letter."
    assert by_field["other"] == "Invalid value."
    for message in by_field.values():
        assert not message.startswith("Value error, ")


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_validation_error_for_missing_body_and_invalid_json(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04: missing body and malformed JSON return 422 with the Error shape."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.post(f"{prefix}/__test-validate-body")
    def validate(payload: _ValidationPayload) -> dict[str, int]:
        return {"count": payload.item.count}

    client = TestClient(app)

    missing_response = client.post(f"{prefix}/__test-validate-body")
    assert missing_response.status_code == 422, name
    missing_body = missing_response.json()
    _assert_error_shape(missing_body, code="validation_error")
    assert len(missing_body["fields"]) >= 1

    invalid_json_response = client.post(
        f"{prefix}/__test-validate-body",
        content=b"{bad json",
        headers={"Content-Type": "application/json"},
    )
    assert invalid_json_response.status_code == 422, name
    invalid_json_body = invalid_json_response.json()
    _assert_error_shape(invalid_json_body, code="validation_error")
    assert len(invalid_json_body["fields"]) >= 1


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_app_error_returns_configured_error_response(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04: AppError is serialized with the shared Error shape."""
    from app.shared.errors import AppError

    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.get(f"{prefix}/__test-app-error")
    def fail() -> dict[str, str]:
        raise AppError(
            status_code=503,
            code="service_unavailable",
            message="Database is unreachable.",
        )

    client = TestClient(app)

    response = client.get(f"{prefix}/__test-app-error")

    assert response.status_code == 503, name
    body = response.json()
    _assert_error_shape(body, code="service_unavailable")
    assert body["message"] == "Database is unreachable."
    assert body["fields"] == []


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_docs_and_openapi_paths(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """SET-08: docs and OpenAPI JSON are served only under the app prefix."""
    client = TestClient(factory())

    docs_response = client.get(f"{prefix}/docs")
    assert docs_response.status_code == 200, name
    assert f"{prefix}/openapi.json" in docs_response.text

    openapi_response = client.get(f"{prefix}/openapi.json")
    assert openapi_response.status_code == 200, name
    openapi_paths = openapi_response.json()["paths"]
    assert isinstance(openapi_paths, dict), name
    for path in openapi_paths:
        assert path.startswith(f"{prefix}/"), (name, path)

    for default_path in ("/docs", "/openapi.json"):
        response = client.get(default_path)
        assert response.status_code == 404, (name, default_path)
        body = response.json()
        _assert_error_shape(body, code="not_found")
        assert body["fields"] == []

    for disabled_path in ("/redoc", "/docs/oauth2-redirect"):
        assert client.get(disabled_path).status_code == 404, (name, disabled_path)
