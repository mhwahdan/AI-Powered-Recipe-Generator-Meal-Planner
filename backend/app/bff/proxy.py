from collections.abc import Mapping
from typing import Any

from fastapi import Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.bff.renewal import UserCoreApi


def forward_to_core_api(
    user_api: UserCoreApi,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    payload: BaseModel | None = None,
) -> Response:
    """Forward a request to the core API via UserCoreApi without copying upstream headers."""
    json_body = payload.model_dump(mode="json") if payload is not None else None
    result = user_api.request(method, path, params=params, json=json_body)
    if result.status_code == 204:
        return Response(status_code=204)
    return JSONResponse(status_code=result.status_code, content=result.data)
