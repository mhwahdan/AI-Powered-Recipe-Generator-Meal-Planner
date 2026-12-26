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
class ClientResponse:
    status_code: int
    data: Any = field(repr=False)


class _HttpClient:
    """Shared HTTP client base for BFF upstream services."""

    _service_name: str
    _unavailable_message: str

    def __init__(self, base_url: str, *, timeout_seconds: float) -> None:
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
            f"{type(self).__name__}(base_url={redact_url(self._base_url)!r}, "
            f"timeout_seconds={self._timeout_seconds!r})"
        )

    def _send(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {access_token}"} if access_token is not None else None
        try:
            return self._client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=json,
            )
        except httpx2.HTTPError as exc:
            logger.warning(
                "%s request %s %s failed (%s)",
                self._service_name,
                method,
                path,
                type(exc).__name__,
            )
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message=self._unavailable_message,
            ) from None

    def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        raise NotImplementedError

    def get(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ClientResponse:
        return self.request("GET", path, access_token=access_token, params=params)

    def post(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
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


class CoreApiClient(_HttpClient):
    """HTTP client for calling the core API from the BFF."""

    _service_name = "Core API"
    _unavailable_message = "Core API is unavailable."

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_API_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(base_url, timeout_seconds=timeout_seconds)

    def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        response = self._send(
            method,
            path,
            access_token=access_token,
            params=params,
            json=json,
        )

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
                    message=self._unavailable_message,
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
                message=self._unavailable_message,
            )

        if response.status_code == 204 and not response.content:
            return ClientResponse(status_code=204, data=None)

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
                message=self._unavailable_message,
            ) from None
        return ClientResponse(status_code=response.status_code, data=data)

    def put(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        return self.request("PUT", path, access_token=access_token, params=params, json=json)

    def delete(
        self,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ClientResponse:
        return self.request("DELETE", path, access_token=access_token, params=params)


class AuthClient(_HttpClient):
    """HTTP client for calling Supabase Auth from the BFF."""

    _service_name = "Auth"
    _unavailable_message = "Authentication service is unavailable."

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_AUTH_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(base_url, timeout_seconds=timeout_seconds)

    def request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        response = self._send(
            method,
            path,
            access_token=access_token,
            params=params,
            json=json,
        )

        if not response.content:
            return ClientResponse(status_code=response.status_code, data=None)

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
        return ClientResponse(status_code=response.status_code, data=data)
