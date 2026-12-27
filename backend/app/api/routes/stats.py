from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.auth import get_current_user
from app.api.dependencies import get_db_session
from app.domain import get_stats as get_user_stats
from app.shared.errors import Error
from app.shared.schemas import Stats, User

router = APIRouter(tags=["stats"])


@router.get(
    "/api/stats",
    operation_id="getStats",
    summary="Totals for the signed-in user",
    response_model=Stats,
    responses={
        401: {
            "model": Error,
            "description": "No valid access token (`not_authenticated`)",
        },
    },
)
def get_stats(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db_session)],
) -> Stats:
    return get_user_stats(session, user_id=current_user.id)
