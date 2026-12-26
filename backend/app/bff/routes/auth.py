from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator

from app.bff.auth import (
    EMAIL_MAX_LENGTH,
    PASSWORD_MAX_BYTES,
    PASSWORD_MIN_LENGTH,
    is_valid_email,
    login_user,
    normalize_email,
    register_user,
    set_session_cookie,
)
from app.bff.clients import AuthClient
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


def _get_auth_client(request: Request) -> AuthClient:
    client = request.app.state.auth_client
    assert isinstance(client, AuthClient)
    return client


def _get_session_store(request: Request) -> SessionStore:
    store = request.app.state.session_store
    assert isinstance(store, SessionStore)
    return store


def _get_settings(request: Request) -> BffSettings:
    settings = request.app.state.settings
    assert isinstance(settings, BffSettings)
    return settings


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
    response: Response,
    auth_client: Annotated[AuthClient, Depends(_get_auth_client)],
    session_store: Annotated[SessionStore, Depends(_get_session_store)],
    settings: Annotated[BffSettings, Depends(_get_settings)],
) -> User:
    user, token = register_user(
        auth_client,
        session_store,
        email=payload.email,
        password=payload.password,
    )
    set_session_cookie(response, token, secure=settings.cookie_secure)
    return user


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
    response: Response,
    auth_client: Annotated[AuthClient, Depends(_get_auth_client)],
    session_store: Annotated[SessionStore, Depends(_get_session_store)],
    settings: Annotated[BffSettings, Depends(_get_settings)],
) -> User:
    user, token = login_user(
        auth_client,
        session_store,
        email=payload.email,
        password=payload.password,
    )
    set_session_cookie(response, token, secure=settings.cookie_secure)
    return user
