import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request

from app.bff.auth import (
    SESSION_COOKIE_NAME,
    build_clear_session_cookie_header,
    parse_auth_session,
)
from app.bff.clients import AuthClient, ClientResponse, CoreApiClient, CoreApiError
from app.bff.sessions import SessionData, SessionEntry, SessionStore, SessionStoreError
from app.bff.settings import BffSettings
from app.shared.errors import AppError

logger = logging.getLogger(__name__)

ACCESS_TOKEN_RENEWAL_MARGIN = timedelta(seconds=30)
REFRESH_LOCK_POLL_INTERVAL_SECONDS = 0.025


class SessionEndedError(AppError):
    """Raised when the user's session has been ended and can no longer be renewed."""

    def __init__(self, *, clear_cookie: bool, cookie_secure: bool) -> None:
        headers = (
            {"Set-Cookie": build_clear_session_cookie_header(secure=cookie_secure)}
            if clear_cookie
            else None
        )
        super().__init__(
            status_code=401,
            code="not_authenticated",
            message="Authentication required.",
            headers=headers,
        )
        self.clear_cookie = clear_cookie


def needs_proactive_renewal(session: SessionData, *, now: datetime | None = None) -> bool:
    """Return True when the access token has strictly less than 30 seconds left."""
    current_time = datetime.now(UTC) if now is None else now.astimezone(UTC)
    return (session.access_token_expires_at - current_time) < ACCESS_TOKEN_RENEWAL_MARGIN


def _is_already_renewed(
    latest: SessionEntry,
    *,
    stale_entry: SessionEntry,
    force: bool,
) -> bool:
    if force:
        return latest.session.access_token != stale_entry.session.access_token
    return not needs_proactive_renewal(latest.session)


def _auth_unavailable() -> AppError:
    return AppError(
        status_code=503,
        code="service_unavailable",
        message="Authentication service is unavailable.",
    )


def renew_session(
    *,
    session_token: str,
    stale_entry: SessionEntry,
    session_store: SessionStore,
    auth_client: AuthClient,
    cookie_secure: bool,
    lock_ttl_seconds: float,
    lock_wait_timeout_seconds: float,
    force: bool,
) -> SessionEntry:
    """Renew a session's tokens using a short Redis lock and compare-and-swap writes."""
    deadline = time.monotonic() + lock_wait_timeout_seconds
    owner: str | None = None

    while owner is None:
        owner = session_store.acquire_refresh_lock(session_token, ttl_seconds=lock_ttl_seconds)
        if owner is not None:
            break
        latest = session_store.get_with_raw(session_token)
        if latest is None:
            raise SessionEndedError(clear_cookie=True, cookie_secure=cookie_secure)
        if _is_already_renewed(latest, stale_entry=stale_entry, force=force):
            return latest
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _auth_unavailable()
        time.sleep(min(REFRESH_LOCK_POLL_INTERVAL_SECONDS, remaining))

    try:
        current = session_store.get_with_raw(session_token)
        if current is None:
            raise SessionEndedError(clear_cookie=True, cookie_secure=cookie_secure)
        if _is_already_renewed(current, stale_entry=stale_entry, force=force):
            return current

        response = auth_client.post(
            "/token",
            params={"grant_type": "refresh_token"},
            json={"refresh_token": current.session.refresh_token},
        )
        status = response.status_code

        if status == 429 or status >= 500 or status < 200 or 300 <= status < 400:
            logger.warning("Auth refresh temporarily failed with status %s", status)
            raise _auth_unavailable()

        if 400 <= status < 500:
            deleted = session_store.delete_if_unchanged(session_token, current.raw)
            if deleted:
                raise SessionEndedError(clear_cookie=True, cookie_secure=cookie_secure)
            latest = session_store.get_with_raw(session_token)
            if latest is not None and latest.raw != current.raw:
                return latest
            raise SessionEndedError(clear_cookie=True, cookie_secure=cookie_secure)

        refreshed = parse_auth_session(response, operation="refresh")
        swapped = session_store.compare_and_swap(session_token, current.raw, refreshed)
        if swapped is not None:
            return swapped

        latest = session_store.get_with_raw(session_token)
        if latest is not None:
            return latest
        raise SessionEndedError(clear_cookie=True, cookie_secure=cookie_secure)
    finally:
        try:
            session_store.release_refresh_lock(session_token, owner)
        except SessionStoreError as exc:
            logger.warning(
                "Failed to release refresh lock (%s)",
                exc.cause_name or type(exc).__name__,
            )


class UserCoreApi:
    """Calls the core API for a signed-in user with transparent token renewal."""

    def __init__(
        self,
        *,
        session_token: str,
        entry: SessionEntry,
        session_store: SessionStore,
        auth_client: AuthClient,
        core_api_client: CoreApiClient,
        cookie_secure: bool,
        lock_ttl_seconds: float,
        lock_wait_timeout_seconds: float,
    ) -> None:
        self._session_token = session_token
        self._entry = entry
        self._session_store = session_store
        self._auth_client = auth_client
        self._core_api_client = core_api_client
        self._cookie_secure = cookie_secure
        self._lock_ttl_seconds = lock_ttl_seconds
        self._lock_wait_timeout_seconds = lock_wait_timeout_seconds

    def __repr__(self) -> str:
        return "UserCoreApi()"

    def _renew(self, *, force: bool) -> SessionEntry:
        return renew_session(
            session_token=self._session_token,
            stale_entry=self._entry,
            session_store=self._session_store,
            auth_client=self._auth_client,
            cookie_secure=self._cookie_secure,
            lock_ttl_seconds=self._lock_ttl_seconds,
            lock_wait_timeout_seconds=self._lock_wait_timeout_seconds,
            force=force,
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        if needs_proactive_renewal(self._entry.session):
            self._entry = self._renew(force=False)
        try:
            return self._core_api_client.request(
                method,
                path,
                access_token=self._entry.session.access_token,
                params=params,
                json=json,
            )
        except CoreApiError as exc:
            if exc.status_code != 401:
                raise
        self._entry = self._renew(force=True)
        return self._core_api_client.request(
            method,
            path,
            access_token=self._entry.session.access_token,
            params=params,
            json=json,
        )

    def get(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> ClientResponse:
        return self.request("GET", path, params=params)

    def post(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        return self.request("POST", path, params=params, json=json)

    def put(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> ClientResponse:
        return self.request("PUT", path, params=params, json=json)

    def delete(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> ClientResponse:
        return self.request("DELETE", path, params=params)


def get_optional_user_core_api(request: Request) -> UserCoreApi | None:
    """Return a UserCoreApi for the request's session cookie, or None if not signed in."""
    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_token:
        return None
    session_store = request.app.state.session_store
    auth_client = request.app.state.auth_client
    core_api_client = request.app.state.core_api_client
    settings = request.app.state.settings
    assert isinstance(session_store, SessionStore)
    assert isinstance(auth_client, AuthClient)
    assert isinstance(core_api_client, CoreApiClient)
    assert isinstance(settings, BffSettings)

    entry = session_store.get_with_raw(session_token)
    if entry is None:
        return None
    return UserCoreApi(
        session_token=session_token,
        entry=entry,
        session_store=session_store,
        auth_client=auth_client,
        core_api_client=core_api_client,
        cookie_secure=settings.cookie_secure,
        lock_ttl_seconds=settings.refresh_lock_ttl_seconds,
        lock_wait_timeout_seconds=settings.refresh_lock_wait_timeout_seconds,
    )


def require_user_core_api(request: Request) -> UserCoreApi:
    """Return a UserCoreApi for the signed-in user or raise 401 not_authenticated."""
    user_api = get_optional_user_core_api(request)
    if user_api is None:
        raise AppError(
            status_code=401,
            code="not_authenticated",
            message="Authentication required.",
        )
    return user_api
