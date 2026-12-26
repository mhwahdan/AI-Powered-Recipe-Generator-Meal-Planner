import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self

import httpx2
from pydantic import ValidationError

from app.bff.settings import (
    DEFAULT_API_TIMEOUT_SECONDS,
    DEFAULT_AUTH_TIMEOUT_SECONDS,
    redact_url,
)
from app.shared.errors import AppError, Error

logger = logging.getLogger(__name__)


class CoreApiError(AppError):
    """Error response passed through unchanged from the core API."""


@dataclass(frozen=True)
class CoreApiResponse:
    status_code: int
    data: Any = field(repr=False)


@dataclass(frozen=True)
class AuthResponse:
    status_code: int
    data: Any = field(repr=False)


class CoreApiClient:
    """HTTP client for calling the core API from the BFF."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._client = httpx2.Client(
            base_url=self._base_url,
            timeout=httpx2.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def trust_env(self) -> bool:
        return self._client.trust_env

    @property
    def is_closed(self) -> bool:
        return self._client.is_closed

    def __repr__(self) -> str:
        return (
            f"CoreApiClient(base_url={redact_url(self._base_url)!r}, "
            f"timeout_seconds={self._timeout_seconds!r})"
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> CoreApiResponse:
        headers: dict[str, str] | None = None
        if access_token is not None:
            headers = {"Authorization": f"Bearer {access_token}"}
        try:
            response = self._client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=json,
            )
        except httpx2.HTTPError as exc:
            logger.warning("Core API request %s %s failed (%s)", method, path, type(exc).__name__)
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message="Core API is unavailable.",
            ) from None

        if response.status_code >= 400:
            try:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("Error body must be a JSON object.")
                error = Error.model_validate(payload)
            except (ValueError, ValidationError):
                logger.warning(
                    "Core API request %s %s returned invalid error body (status %s)",
                    method,
                    path,
                    response.status_code,
                )
                raise AppError(
                    status_code=503,
                    code="service_unavailable",
                    message="Core API is unavailable.",
                ) from None
            raise CoreApiError(
                status_code=response.status_code,
                code=error.code,
                message=error.message,
                fields=error.fields,
            )

        if 300 <= response.status_code < 400:
            logger.warning(
                "Core API request %s %s returned unexpected redirect (status %s)",
                method,
                path,
                response.status_code,
            )
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message="Core API is unavailable.",
            )

        if response.status_code == 204 and not response.content:
            return CoreApiResponse(status_code=204, data=None)

        try:
            data = response.json()
        except ValueError:
            logger.warning(
                "Core API request %s %s returned invalid JSON (status %s)",
                method,
                path,
                response.status_code,
            )
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message="Core API is unavailable.",
            ) from None
        return CoreApiResponse(status_code=response.status_code, data=data)

    def get(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> CoreApiResponse:
        return self.request("GET", path, access_token=access_token, params=params)

    def post(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> CoreApiResponse:
        return self.request("POST", path, access_token=access_token, params=params, json=json)

    def put(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> CoreApiResponse:
        return self.request("PUT", path, access_token=access_token, params=params, json=json)

    def delete(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> CoreApiResponse:
        return self.request("DELETE", path, access_token=access_token, params=params)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()


class AuthClient:
    """HTTP client for calling Supabase Auth from the BFF."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_AUTH_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._client = httpx2.Client(
            base_url=self._base_url,
            timeout=httpx2.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def trust_env(self) -> bool:
        return self._client.trust_env

    @property
    def is_closed(self) -> bool:
        return self._client.is_closed

    def __repr__(self) -> str:
        return (
            f"AuthClient(base_url={redact_url(self._base_url)!r}, "
            f"timeout_seconds={self._timeout_seconds!r})"
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> AuthResponse:
        headers: dict[str, str] | None = None
        if access_token is not None:
            headers = {"Authorization": f"Bearer {access_token}"}
        try:
            response = self._client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=json,
            )
        except httpx2.HTTPError as exc:
            logger.warning("Auth request %s %s failed (%s)", method, path, type(exc).__name__)
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message="Authentication service is unavailable.",
            ) from None

        if not response.content:
            return AuthResponse(status_code=response.status_code, data=None)

        try:
            data: Any = response.json()
        except ValueError:
            logger.warning(
                "Auth request %s %s returned invalid JSON (status %s)",
                method,
                path,
                response.status_code,
            )
            data = None
        return AuthResponse(status_code=response.status_code, data=data)

    def get(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> AuthResponse:
        return self.request("GET", path, access_token=access_token, params=params)

    def post(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> AuthResponse:
        return self.request("POST", path, access_token=access_token, params=params, json=json)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()
