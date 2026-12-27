from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.bff.access import require_user_core_api
from app.bff.proxy import forward_to_core_api
from app.bff.renewal import UserCoreApi
from app.shared.errors import Error
from app.shared.schemas import Stats

router = APIRouter(tags=["stats"])


@router.get(
    "/bff/stats",
    operation_id="bffGetStats",
    summary="Totals for the signed-in user",
    response_model=Stats,
    responses={
        401: {"model": Error, "description": "No valid session (`not_authenticated`)"},
    },
)
def bff_get_stats(
    user_api: Annotated[UserCoreApi, Depends(require_user_core_api)],
) -> Response:
    return forward_to_core_api(user_api, "GET", "/api/stats")
