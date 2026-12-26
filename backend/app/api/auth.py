import logging
import threading
import time
from collections.abc import Callable
from typing import Annotated
from uuid import UUID

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from fastapi import Depends, Request
from jwt.algorithms import ECAlgorithm
from jwt.exceptions import PyJWTError

from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError
from app.shared.schemas import User

logger = logging.getLogger(__name__)

JWT_ISSUER = "meal-planner-auth"
JWT_AUDIENCE = "authenticated"
JWKS_CACHE_TTL_SECONDS = 600.0
JWKS_MIN_REFRESH_INTERVAL_SECONDS = 10.0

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
    """Caches ES256 public keys in memory from Supabase Auth's JWKS endpoint.

    Keys are refreshed after 10 minutes or when a token names an unknown kid,
    with at most one fetch attempt every 10 seconds (including failed attempts).
    If a fetch fails or returns no usable ES256 keys, known keys stay in use.
    JwksUnavailableError (HTTP 503) is raised only when no keys are known at all.
    """

    def __init__(
        self,
        jwks_url: str,
        *,
        timeout_seconds: float,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._jwks_url = jwks_url
        self._clock = time.monotonic if clock is None else clock
        self._client = httpx2.Client(
            timeout=httpx2.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        )
        self._lock = threading.Lock()
        self._keys: dict[str, EllipticCurvePublicKey] = {}
        self._last_success_at: float | None = None
        self._last_attempt_at: float | None = None

    def _fetch_keys(self) -> dict[str, EllipticCurvePublicKey]:
        response = self._client.get(self._jwks_url)
        if response.status_code != 200:
            raise RuntimeError(f"JWKS endpoint returned HTTP {response.status_code}.")
        keys = _parse_es256_public_keys(response.json())
        if not keys:
            raise ValueError("JWKS response contained no usable ES256 public keys.")
        return keys

    def _refresh(self) -> None:
        try:
            fetched_keys = self._fetch_keys()
        except Exception as exc:
            logger.warning("JWKS refresh failed (%s)", type(exc).__name__)
            self._last_attempt_at = self._clock()
            return
        now = self._clock()
        self._keys = fetched_keys
        self._last_success_at = now
        self._last_attempt_at = now

    def get_key(self, kid: str) -> EllipticCurvePublicKey | None:
        now = self._clock()
        keys = self._keys
        last_success = self._last_success_at
        known_key = keys.get(kid)
        if (
            known_key is not None
            and last_success is not None
            and (now - last_success) < JWKS_CACHE_TTL_SECONDS
        ):
            return known_key

        if not self._lock.acquire(blocking=known_key is None):
            return known_key

        try:
            now = self._clock()
            known_key = self._keys.get(kid)
            cache_expired = (
                self._last_success_at is None
                or (now - self._last_success_at) >= JWKS_CACHE_TTL_SECONDS
            )
            needs_refresh = (not self._keys) or cache_expired or (known_key is None)
            can_attempt = (
                self._last_attempt_at is None
                or (now - self._last_attempt_at) >= JWKS_MIN_REFRESH_INTERVAL_SECONDS
            )
            if needs_refresh and can_attempt:
                self._refresh()
            if not self._keys:
                raise JwksUnavailableError("No cached JWKS keys available.")
            return self._keys.get(kid)
        finally:
            self._lock.release()

    def close(self) -> None:
        self._client.close()


class AccessTokenVerifier:
    """Verifies ES256 access tokens issued by Supabase Auth."""

    def __init__(self, key_store: JwksKeyStore) -> None:
        self._key_store = key_store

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
            logger.warning("Authentication service JWKS keys unavailable")
            raise AppError(
                status_code=503,
                code="service_unavailable",
                message=SERVICE_UNAVAILABLE_MESSAGE,
            ) from None

        if public_key is None:
            raise _not_authenticated()

        try:
            # No clock leeway is allowed (PyJWT defaults to leeway=0, verifying all claims).
            claims = jwt.decode(
                token,
                key=public_key,
                algorithms=["ES256"],
                issuer=JWT_ISSUER,
                audience=JWT_AUDIENCE,
                options={"require": ["exp", "sub", "iss", "aud"]},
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


def require_access_token(request: Request) -> User | None:
    """Require a valid ES256 access token on every route not in PUBLIC_API_ENDPOINTS."""
    if (request.method.upper(), request.url.path) in PUBLIC_API_ENDPOINTS:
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
