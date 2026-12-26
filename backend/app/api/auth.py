import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Annotated
from uuid import UUID

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from fastapi import Depends, Request
from jwt.algorithms import ECAlgorithm
from jwt.exceptions import PyJWTError

from app.shared.errors import AppError
from app.shared.schemas import User

logger = logging.getLogger(__name__)

PUBLIC_API_ENDPOINTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/health"),
        ("GET", "/api/config"),
        ("GET", "/api/docs"),
        ("GET", "/api/openapi.json"),
    }
)


class JwksUnavailableError(RuntimeError):
    """Raised when public keys cannot be fetched and no cached keys exist."""


def _not_authenticated() -> AppError:
    return AppError(
        status_code=401,
        code="not_authenticated",
        message="Authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _parse_es256_public_keys(payload: object) -> dict[str, EllipticCurvePublicKey]:
    if not isinstance(payload, dict):
        raise ValueError("JWKS payload must be a JSON object.")
    raw_keys = payload.get("keys")
    if not isinstance(raw_keys, list):
        raise ValueError("JWKS payload must contain a 'keys' list.")

    parsed: dict[str, EllipticCurvePublicKey] = {}
    for entry in raw_keys:
        if not isinstance(entry, dict):
            continue
        if "d" in entry:
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            continue
        if entry.get("kty") != "EC" or entry.get("crv") != "P-256":
            continue
        alg = entry.get("alg")
        if alg is not None and alg != "ES256":
            continue
        use = entry.get("use")
        if use is not None and use != "sig":
            continue
        key_ops = entry.get("key_ops")
        if key_ops is not None and (not isinstance(key_ops, list) or "verify" not in key_ops):
            continue

        try:
            key = ECAlgorithm.from_jwk(entry)
        except (PyJWTError, TypeError, ValueError):
            continue

        if isinstance(key, EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1):
            parsed[kid] = key

    return parsed


class JwksKeyStore:
    """Thread-safe in-memory cache of ES256 public keys fetched from Supabase Auth JWKS."""

    def __init__(
        self,
        jwks_url: str,
        *,
        timeout_seconds: float,
        cache_ttl_seconds: float,
        min_refresh_interval_seconds: float,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._jwks_url = jwks_url
        self._cache_ttl_seconds = cache_ttl_seconds
        self._min_refresh_interval_seconds = min_refresh_interval_seconds
        self._clock = time.monotonic if clock is None else clock
        self._client = httpx2.Client(
            timeout=httpx2.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )
        self._condition = threading.Condition(threading.Lock())
        self._keys: dict[str, EllipticCurvePublicKey] = {}
        self._last_success_at: float | None = None
        self._last_attempt_at: float | None = None
        self._refreshing = False

    def _can_attempt_refresh(self, now: float) -> bool:
        if self._last_attempt_at is None:
            return True
        return (now - self._last_attempt_at) >= self._min_refresh_interval_seconds

    def _is_cache_expired(self, now: float) -> bool:
        if self._last_success_at is None:
            return True
        return (now - self._last_success_at) >= self._cache_ttl_seconds

    def _fetch_keys(self) -> dict[str, EllipticCurvePublicKey]:
        response = self._client.get(self._jwks_url)
        if response.status_code != 200:
            raise RuntimeError(f"JWKS endpoint returned HTTP {response.status_code}.")
        keys = _parse_es256_public_keys(response.json())
        if not keys:
            raise ValueError("JWKS response contained no usable ES256 public keys.")
        return keys

    def get_key(self, kid: str) -> EllipticCurvePublicKey | None:
        with self._condition:
            while True:
                now = self._clock()
                known_key = self._keys.get(kid)
                has_keys = bool(self._keys)
                needs_refresh = (not has_keys) or self._is_cache_expired(now) or (known_key is None)

                if not needs_refresh:
                    return known_key

                if self._refreshing:
                    if known_key is not None:
                        return known_key
                    self._condition.wait()
                    continue

                if not self._can_attempt_refresh(now):
                    if not has_keys:
                        raise JwksUnavailableError("No cached JWKS keys available.")
                    return known_key

                self._refreshing = True
                break

        fetched_keys: dict[str, EllipticCurvePublicKey] | None = None
        failure_name: str | None = None
        try:
            fetched_keys = self._fetch_keys()
        except Exception as exc:
            failure_name = type(exc).__name__
        finally:
            finished_at = self._clock()
            with self._condition:
                self._last_attempt_at = finished_at
                if fetched_keys is not None:
                    self._keys = fetched_keys
                    self._last_success_at = finished_at
                has_keys = bool(self._keys)
                resolved_key = self._keys.get(kid)
                self._refreshing = False
                self._condition.notify_all()

        if failure_name is not None:
            logger.warning("JWKS refresh failed (%s)", failure_name)
        if not has_keys:
            raise JwksUnavailableError("No cached JWKS keys available.")
        return resolved_key

    def close(self) -> None:
        self._client.close()


class AccessTokenVerifier:
    """Verifies ES256 access tokens issued by Supabase Auth."""

    def __init__(
        self,
        key_store: JwksKeyStore,
        *,
        issuer: str,
        audience: str,
    ) -> None:
        self._key_store = key_store
        self._issuer = issuer
        self._audience = audience

    def verify(self, token: str) -> User:
        try:
            header = jwt.get_unverified_header(token)
        except PyJWTError:
            raise _not_authenticated() from None

        if header.get("alg") != "ES256":
            raise _not_authenticated()

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise _not_authenticated()

        try:
            public_key = self._key_store.get_key(kid)
        except JwksUnavailableError:
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message="Authentication service is unavailable.",
            ) from None

        if public_key is None:
            raise _not_authenticated()

        try:
            claims = jwt.decode(
                token,
                key=public_key,
                algorithms=["ES256"],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["exp", "sub", "iss", "aud"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except PyJWTError:
            raise _not_authenticated() from None

        raw_exp = claims.get("exp")
        if isinstance(raw_exp, bool) or not isinstance(raw_exp, (int, float)):
            raise _not_authenticated()

        raw_sub = claims.get("sub")
        if not isinstance(raw_sub, str):
            raise _not_authenticated()
        try:
            user_id = UUID(raw_sub)
        except ValueError:
            raise _not_authenticated() from None
        if str(user_id) != raw_sub.lower():
            raise _not_authenticated()

        raw_email = claims.get("email")
        if not isinstance(raw_email, str) or not raw_email.strip():
            raise _not_authenticated()

        return User(id=user_id, email=raw_email)


def extract_bearer_token(authorization: str | None) -> str:
    """Extract a Bearer token from an Authorization header or raise 401."""
    if not authorization:
        raise _not_authenticated()
    parts = authorization.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise _not_authenticated()
    return parts[1]


def _matched_route_path(request: Request) -> str:
    fastapi_scope = request.scope.get("fastapi")
    if isinstance(fastapi_scope, Mapping):
        ctx = fastapi_scope.get("effective_route_context")
        ctx_path = getattr(ctx, "path", None)
        if isinstance(ctx_path, str):
            return ctx_path
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str):
        return route_path
    return request.url.path


def require_access_token(request: Request) -> User | None:
    """Require a valid ES256 access token on every route not in PUBLIC_API_ENDPOINTS."""
    if (request.method.upper(), _matched_route_path(request)) in PUBLIC_API_ENDPOINTS:
        return None
    token = extract_bearer_token(request.headers.get("authorization"))
    verifier = request.app.state.token_verifier
    assert isinstance(verifier, AccessTokenVerifier)
    user = verifier.verify(token)
    request.state.current_user = user
    return user


def get_current_user(
    user: Annotated[User | None, Depends(require_access_token)],
) -> User:
    """Return the authenticated user verified by require_access_token."""
    if user is None:
        raise _not_authenticated()
    return user
