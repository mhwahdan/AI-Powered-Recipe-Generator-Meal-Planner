from typing import Annotated

from fastapi import Depends, Request

from app.bff.renewal import UserCoreApi, get_optional_user_core_api
from app.shared.errors import AppError

PUBLIC_BFF_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/bff/health"),
        ("GET", "/bff/bootstrap"),
        ("POST", "/bff/auth/register"),
        ("POST", "/bff/auth/login"),
        ("POST", "/bff/auth/demo"),
        ("POST", "/bff/auth/logout"),
        ("GET", "/bff/docs"),
        ("GET", "/bff/openapi.json"),
    }
)


def require_session(request: Request) -> UserCoreApi | None:
    """Require a valid session cookie on every BFF route not in PUBLIC_BFF_ENDPOINTS."""
    if (request.method.upper(), request.url.path) in PUBLIC_BFF_ENDPOINTS:
        return None
    user_api = get_optional_user_core_api(request)
    if user_api is None:
        raise AppError(
            status_code=401,
            code="not_authenticated",
            message="Authentication required.",
        )
    return user_api


def require_user_core_api(
    user_api: Annotated[UserCoreApi | None, Depends(require_session)],
) -> UserCoreApi:
    """Return the UserCoreApi verified by require_session or raise 401 not_authenticated."""
    if user_api is None:
        raise AppError(
            status_code=401,
            code="not_authenticated",
            message="Authentication required.",
        )
    return user_api
