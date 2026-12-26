from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator

from app.bff.auth import (
    EMAIL_MAX_LENGTH,
    PASSWORD_MAX_BYTES,
    PASSWORD_MIN_LENGTH,
    SESSION_COOKIE_NAME,
    authenticate_demo_user,
    clear_session_cookie,
    complete_sign_in,
    end_session,
    is_valid_email,
    login_user,
    normalize_email,
    register_user,
)
from app.bff.clients import AuthClient
from app.bff.dependencies import get_auth_client, get_session_store, get_settings
from app.bff.sessions import SessionStore
from app.bff.settings import BffSettings
from app.shared.errors import Error
from app.shared.schemas import User

router = APIRouter(tags=["auth"])


def _check_password_bytes(value: str) -> str:
    if len(value.encode("utf-8")) > PASSWORD_MAX_BYTES:
        raise ValueError("Password must be at most 72 bytes.")
    return value


class RegisterRequest(BaseModel):
    email: str = Field(max_length=EMAIL_MAX_LENGTH, json_schema_extra={"format": "email"})
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_BYTES, repr=False)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: object) -> object:
        return normalize_email(value) if isinstance(value, str) else value

    @field_validator("email", mode="after")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        if not is_valid_email(value):
            raise ValueError("Enter a valid email address.")
        return value

    @field_validator("password", mode="after")
    @classmethod
    def _validate_password_bytes(cls, value: str) -> str:
        return _check_password_bytes(value)


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=EMAIL_MAX_LENGTH)
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_BYTES, repr=False)

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("password", mode="after")
    @classmethod
    def _validate_password_bytes(cls, value: str) -> str:
        return _check_password_bytes(value)


@router.post(
    "/bff/auth/register",
    operation_id="bffRegister",
    summary="Create an account and sign in",
    status_code=201,
    response_model=User,
    responses={
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        409: {"model": Error, "description": "Email already registered (`email_taken`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    auth_client: Annotated[AuthClient, Depends(get_auth_client)],
    session_store: Annotated[SessionStore, Depends(get_session_store)],
    settings: Annotated[BffSettings, Depends(get_settings)],
) -> User:
    session_data = register_user(
        auth_client,
        email=payload.email,
        password=payload.password,
    )
    return complete_sign_in(
        request=request,
        response=response,
        session_data=session_data,
        session_store=session_store,
        auth_client=auth_client,
        settings=settings,
    )


@router.post(
    "/bff/auth/login",
    operation_id="bffLogin",
    summary="Sign in",
    status_code=200,
    response_model=User,
    responses={
        401: {"model": Error, "description": "Wrong email or password (`invalid_credentials`)"},
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        422: {"model": Error, "description": "Invalid input (`validation_error`)"},
    },
)
def bff_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    auth_client: Annotated[AuthClient, Depends(get_auth_client)],
    session_store: Annotated[SessionStore, Depends(get_session_store)],
    settings: Annotated[BffSettings, Depends(get_settings)],
) -> User:
    session_data = login_user(
        auth_client,
        email=payload.email,
        password=payload.password,
    )
    return complete_sign_in(
        request=request,
        response=response,
        session_data=session_data,
        session_store=session_store,
        auth_client=auth_client,
        settings=settings,
    )


@router.post(
    "/bff/auth/demo",
    operation_id="bffLoginDemo",
    summary="Sign in as the demo user",
    status_code=200,
    response_model=User,
    responses={
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
        404: {
            "model": Error,
            "description": "The demo account is turned off (`demo_disabled`)",
        },
    },
)
def bff_login_demo(
    request: Request,
    response: Response,
    auth_client: Annotated[AuthClient, Depends(get_auth_client)],
    session_store: Annotated[SessionStore, Depends(get_session_store)],
    settings: Annotated[BffSettings, Depends(get_settings)],
) -> User:
    session_data = authenticate_demo_user(
        auth_client,
        demo_account_enabled=settings.demo_account_enabled,
        demo_password=settings.demo_password,
    )
    return complete_sign_in(
        request=request,
        response=response,
        session_data=session_data,
        session_store=session_store,
        auth_client=auth_client,
        settings=settings,
    )


@router.post(
    "/bff/auth/logout",
    operation_id="bffLogout",
    summary="Sign out",
    description="Public, so that signing out twice also succeeds.",
    status_code=204,
    response_class=Response,
    responses={
        403: {"model": Error, "description": "Sent from another website (`origin_mismatch`)"},
    },
)
def bff_logout(
    request: Request,
    auth_client: Annotated[AuthClient, Depends(get_auth_client)],
    session_store: Annotated[SessionStore, Depends(get_session_store)],
    settings: Annotated[BffSettings, Depends(get_settings)],
) -> Response:
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if session_token:
        end_session(
            session_token=session_token,
            session_store=session_store,
            auth_client=auth_client,
            lock_ttl_seconds=settings.refresh_lock_ttl_seconds,
            lock_wait_timeout_seconds=settings.refresh_lock_wait_timeout_seconds,
        )
    response = Response(status_code=204)
    clear_session_cookie(response, secure=settings.cookie_secure)
    return response
