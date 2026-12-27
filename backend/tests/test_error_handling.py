from collections.abc import Callable
from enum import StrEnum
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, field_validator

from app.api.auth import require_access_token
from app.api.main import create_app as create_api_app
from app.bff.access import require_session
from app.bff.main import create_app as create_bff_app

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
def test_http_503_uses_friendly_service_unavailable_message(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04: Starlette HTTP 503 uses the shared friendly service_unavailable message."""
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE

    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.get(f"{prefix}/__test-http-503")
    def unavailable() -> dict[str, str]:
        raise StarletteHTTPException(status_code=503)

    client = TestClient(app)

    response = client.get(f"{prefix}/__test-http-503")

    assert response.status_code == 503, name
    body = response.json()
    _assert_error_shape(body, code="service_unavailable")
    assert body["message"] == SERVICE_UNAVAILABLE_MESSAGE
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


class _SampleDiet(StrEnum):
    VEGAN = "vegan"


class _FriendlyValidationPayload(BaseModel):
    req_missing: str
    req_non_empty: str = Field(min_length=1)
    min_chars: str = Field(min_length=8)
    max_char_one: str = Field(max_length=1)
    max_chars: str = Field(max_length=254)
    list_min_one: list[str] = Field(min_length=1)
    list_min_two: list[str] = Field(min_length=2)
    list_max_one: list[str] = Field(max_length=1)
    list_max_three: list[str] = Field(max_length=3)
    num_ge: int = Field(ge=1)
    num_le: int = Field(le=12)
    num_gt: int = Field(gt=0)
    num_lt: int = Field(lt=5)
    num_int: int
    item_id: UUID
    diet: _SampleDiet
    text_field: str
    email: str

    @field_validator("email")
    @classmethod
    def _check_email(cls, value: str) -> str:
        raise ValueError("Enter a valid email address.")


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_validation_error_uses_friendly_messages_for_pydantic_types(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04, UI-02: Pydantic validation errors map to clear user-facing messages."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.post(f"{prefix}/__test-friendly-validation")
    def validate(payload: _FriendlyValidationPayload) -> dict[str, str]:
        return {"email": payload.email}

    client = TestClient(app)

    response = client.post(
        f"{prefix}/__test-friendly-validation",
        json={
            "req_non_empty": "",
            "min_chars": "short",
            "max_char_one": "ab",
            "max_chars": "x" * 255,
            "list_min_one": [],
            "list_min_two": ["a"],
            "list_max_one": ["a", "b"],
            "list_max_three": ["a", "b", "c", "d"],
            "num_ge": 0,
            "num_le": 13,
            "num_gt": 0,
            "num_lt": 5,
            "num_int": "abc",
            "item_id": "not-a-uuid",
            "diet": "other",
            "text_field": 123,
            "email": "bad",
        },
    )

    assert response.status_code == 422, name
    body = response.json()
    _assert_error_shape(body, code="validation_error")
    assert body["message"] == "Some fields need your attention."

    by_field = {entry["field"]: entry["message"] for entry in body["fields"]}
    assert by_field == {
        "req_missing": "This field is required.",
        "req_non_empty": "This field is required.",
        "min_chars": "Use at least 8 characters.",
        "max_char_one": "Use at most 1 character.",
        "max_chars": "Use at most 254 characters.",
        "list_min_one": "Must have at least 1 item.",
        "list_min_two": "Must have at least 2 items.",
        "list_max_one": "Must have at most 1 item.",
        "list_max_three": "Must have at most 3 items.",
        "num_ge": "Must be at least 1.",
        "num_le": "Must be at most 12.",
        "num_gt": "Must be greater than 0.",
        "num_lt": "Must be less than 5.",
        "num_int": "Invalid value.",
        "item_id": "Invalid value.",
        "diet": "Invalid value.",
        "text_field": "Invalid value.",
        "email": "Enter a valid email address.",
    }
    for message in by_field.values():
        for phrase in ("String should", "List should", "Input should", "Field required"):
            assert phrase not in message

    invalid_json_response = client.post(
        f"{prefix}/__test-friendly-validation",
        content=b"{bad json",
        headers={"Content-Type": "application/json"},
    )
    assert invalid_json_response.status_code == 422, name
    invalid_json_body = invalid_json_response.json()
    _assert_error_shape(invalid_json_body, code="validation_error")
    assert invalid_json_body["message"] == "Some fields need your attention."
    assert all(entry["message"] == "Invalid value." for entry in invalid_json_body["fields"])


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_invalid_utf8_json_body_returns_422_validation_error(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04, SET-14: non-UTF-8 JSON request bodies return 422 validation_error."""
    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.post(f"{prefix}/__test-utf8-body")
    def validate(payload: _ValidationPayload) -> dict[str, int]:
        return {"count": payload.item.count}

    client = TestClient(app)

    for payload in (
        b"\xff",
        b'{"password": "\x80", "item": {"count": 1}}',
        b"\xfe\xff\x00",
    ):
        response = client.post(
            f"{prefix}/__test-utf8-body",
            content=payload,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 422, (name, payload)
        body = response.json()
        _assert_error_shape(body, code="validation_error")
        assert body["message"] == "Some fields need your attention."
        assert body["fields"] == [{"field": "body", "message": "Invalid value."}]


@pytest.mark.parametrize(("name", "prefix", "factory"), APPS)
def test_other_http_400_stays_400(
    name: str,
    prefix: str,
    factory: Callable[[], FastAPI],
) -> None:
    """GEN-04, SET-14: HTTP 400 errors unrelated to UTF-8 decoding remain 400."""
    from starlette.exceptions import HTTPException as StarletteHTTPException

    app = factory()
    if name == "api":
        app.dependency_overrides[require_access_token] = lambda: None
    else:
        app.dependency_overrides[require_session] = lambda: None

    @app.get(f"{prefix}/__test-http-400")
    def bad_request() -> dict[str, str]:
        raise StarletteHTTPException(status_code=400, detail="Bad request.")

    client = TestClient(app)

    response = client.get(f"{prefix}/__test-http-400")

    assert response.status_code == 400, name
    body = response.json()
    _assert_error_shape(body, code="validation_error")
    assert body["message"] == "Invalid request."
    assert body["fields"] == []
