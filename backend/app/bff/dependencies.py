from fastapi import Request

from app.bff.clients import AuthClient, CoreApiClient
from app.bff.sessions import SessionStore
from app.bff.settings import BffSettings


def get_settings(request: Request) -> BffSettings:
    """Return the BFF settings stored on app.state."""
    settings = request.app.state.settings
    assert isinstance(settings, BffSettings)
    return settings


def get_session_store(request: Request) -> SessionStore:
    """Return the Redis session store stored on app.state."""
    store = request.app.state.session_store
    assert isinstance(store, SessionStore)
    return store


def get_core_api_client(request: Request) -> CoreApiClient:
    """Return the core API HTTP client stored on app.state."""
    client = request.app.state.core_api_client
    assert isinstance(client, CoreApiClient)
    return client


def get_auth_client(request: Request) -> AuthClient:
    """Return the Supabase Auth HTTP client stored on app.state."""
    client = request.app.state.auth_client
    assert isinstance(client, AuthClient)
    return client
