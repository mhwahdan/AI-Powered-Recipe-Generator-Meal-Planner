from collections.abc import Callable, Mapping
from typing import Any

from fastapi import Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.bff.clients import ClientResponse
from app.bff.renewal import UserCoreApi


def request_core_api(
    user_api: UserCoreApi,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    payload: BaseModel | None = None,
) -> ClientResponse:
    """Send a request to the core API via UserCoreApi and return its parsed response."""
    json_body = payload.model_dump(mode="json") if payload is not None else None
    return user_api.request(method, path, params=params, json=json_body)


def forward_to_core_api(
    user_api: UserCoreApi,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    payload: BaseModel | None = None,
    transform: Callable[[Any], BaseModel] | None = None,
) -> Response:
    """Forward a request to the core API via UserCoreApi without copying upstream headers."""
    result = request_core_api(user_api, method, path, params=params, payload=payload)
    if result.status_code == 204:
        return Response(status_code=204)
    content = (
        transform(result.data).model_dump(mode="json") if transform is not None else result.data
    )
    return JSONResponse(status_code=result.status_code, content=content)
