import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_LOC_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})
_VALUE_ERROR_PREFIX = "Value error, "

SERVICE_UNAVAILABLE_MESSAGE = "The service is temporarily unavailable. Please try again."

_HTTP_STATUS_ERRORS: dict[int, tuple[str, str]] = {
    401: ("not_authenticated", "Authentication required."),
    404: ("not_found", "Not found."),
    405: ("method_not_allowed", "Method not allowed."),
    422: ("validation_error", "Some fields need your attention."),
    503: ("service_unavailable", SERVICE_UNAVAILABLE_MESSAGE),
}


class FieldError(BaseModel):
    field: str
    message: str


class Error(BaseModel):
    code: str
    message: str
    fields: list[FieldError]


class AppError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        fields: Sequence[FieldError] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = list(fields) if fields is not None else []
        self.headers = dict(headers) if headers is not None else None


def build_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    fields: Sequence[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    payload = Error(
        code=code,
        message=message,
        fields=list(fields) if fields is not None else [],
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(mode="json"),
        headers=dict(headers) if headers is not None else None,
    )


def _format_error_loc(loc: Sequence[Any]) -> str:
    parts = [str(part) for part in loc]
    if len(parts) > 1 and parts[0] in _LOC_PREFIXES:
        parts = parts[1:]
    return ".".join(parts) if parts else "request"


def _map_http_status(status_code: int) -> tuple[str, str]:
    mapped = _HTTP_STATUS_ERRORS.get(status_code)
    if mapped is not None:
        return mapped
    if status_code >= 500:
        return ("internal_error", "An unexpected error occurred.")
    return ("validation_error", "Invalid request.")


async def _handle_app_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    return build_error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        fields=exc.fields,
        headers=exc.headers,
    )


async def _handle_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 400 and isinstance(exc.__cause__, UnicodeDecodeError):
        return build_error_response(
            status_code=422,
            code="validation_error",
            message="Some fields need your attention.",
            fields=[FieldError(field="body", message="Invalid value.")],
            headers=exc.headers,
        )
    code, message = _map_http_status(exc.status_code)
    return build_error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        headers=exc.headers,
    )


def _get_int(ctx: Mapping[str, Any], key: str) -> int | None:
    value = ctx.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _get_number(ctx: Mapping[str, Any], key: str) -> int | float | Decimal | None:
    value = ctx.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return value


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def _length_unit(err: Mapping[str, Any], count: int) -> str:
    if isinstance(err.get("input"), str):
        return _plural(count, "character", "characters")
    return _plural(count, "item", "items")


def _format_value_error_message(raw_message: Any) -> str:
    if raw_message is None:
        return "Invalid value."
    message = str(raw_message).lstrip()
    if message.startswith(_VALUE_ERROR_PREFIX):
        message = message.removeprefix(_VALUE_ERROR_PREFIX)
    return message.strip() or "Invalid value."


def _format_validation_error(err: Mapping[str, Any]) -> str:
    error_type = err.get("type")
    raw_ctx = err.get("ctx")
    ctx: Mapping[str, Any] = raw_ctx if isinstance(raw_ctx, Mapping) else {}

    if error_type == "missing":
        return "This field is required."
    if error_type == "string_too_short":
        min_length = _get_int(ctx, "min_length")
        if min_length == 1:
            return "This field is required."
        if min_length is not None and min_length > 1:
            return f"Use at least {min_length} characters."
        return "Invalid value."
    if error_type == "string_too_long":
        max_length = _get_int(ctx, "max_length")
        if max_length is not None and max_length >= 0:
            return f"Use at most {max_length} {_plural(max_length, 'character', 'characters')}."
        return "Invalid value."
    if error_type == "too_short":
        min_length = _get_int(ctx, "min_length")
        if min_length is not None and min_length >= 0:
            return f"Must have at least {min_length} {_length_unit(err, min_length)}."
        return "Invalid value."
    if error_type == "too_long":
        max_length = _get_int(ctx, "max_length")
        if max_length is not None and max_length >= 0:
            return f"Must have at most {max_length} {_length_unit(err, max_length)}."
        return "Invalid value."
    if error_type == "greater_than_equal":
        ge = _get_number(ctx, "ge")
        return f"Must be at least {ge}." if ge is not None else "Invalid value."
    if error_type == "greater_than":
        gt = _get_number(ctx, "gt")
        return f"Must be greater than {gt}." if gt is not None else "Invalid value."
    if error_type == "less_than_equal":
        le = _get_number(ctx, "le")
        return f"Must be at most {le}." if le is not None else "Invalid value."
    if error_type == "less_than":
        lt = _get_number(ctx, "lt")
        return f"Must be less than {lt}." if lt is not None else "Invalid value."
    if error_type == "value_error":
        return _format_value_error_message(err.get("msg"))
    return "Invalid value."


async def _handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    fields = [
        FieldError(
            field=_format_error_loc(err.get("loc", ())),
            message=_format_validation_error(err),
        )
        for err in exc.errors()
    ]
    return build_error_response(
        status_code=422,
        code="validation_error",
        message="Some fields need your attention.",
        fields=fields,
    )


async def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled exception on %s %s", request.method, request.url.path, exc_info=exc)
    return build_error_response(
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, _handle_unexpected_exception)
