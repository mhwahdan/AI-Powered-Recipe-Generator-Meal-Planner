import ipaddress
import re

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.shared.errors import build_error_response

ORIGIN_CHECKED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_FORBIDDEN_AUTHORITY_CHARS = frozenset({"/", "?", "#", "@", "\\"})
_HOST_RE = re.compile(r"^[A-Za-z0-9.-]+$")


def _parse_port(raw_port: str) -> int | None:
    if not raw_port or not raw_port.isascii() or not raw_port.isdigit():
        return None
    if raw_port.startswith("0"):
        return None
    port = int(raw_port)
    return port if 1 <= port <= 65535 else None


def _parse_host_port(authority: str, *, default_port: int) -> tuple[str, int] | None:
    if not authority or any(ch.isspace() or ch in _FORBIDDEN_AUTHORITY_CHARS for ch in authority):
        return None

    if authority.startswith("["):
        close_idx = authority.find("]")
        if close_idx == -1:
            return None
        raw_addr = authority[1:close_idx]
        rest = authority[close_idx + 1 :]
        try:
            host = ipaddress.IPv6Address(raw_addr).compressed
        except ValueError:
            return None
        if not rest:
            return (f"[{host}]", default_port)
        if not rest.startswith(":"):
            return None
        port = _parse_port(rest[1:])
        return (f"[{host}]", port) if port is not None else None

    if "[" in authority or "]" in authority:
        return None

    if ":" in authority:
        raw_host, raw_port = authority.split(":", 1)
        if ":" in raw_port:
            return None
        port = _parse_port(raw_port)
        if port is None:
            return None
    else:
        raw_host = authority
        port = default_port

    if not raw_host or not _HOST_RE.fullmatch(raw_host):
        return None
    return (raw_host.lower(), port)


def is_origin_allowed(origin: str, host: str) -> bool:
    """Return True if Origin's host and port match Host, normalizing default ports."""
    parts = origin.split("://")
    if len(parts) != 2:
        return False
    raw_scheme, authority = parts
    scheme = raw_scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        return False
    default_port = 80 if scheme == "http" else 443
    origin_hp = _parse_host_port(authority, default_port=default_port)
    host_hp = _parse_host_port(host, default_port=default_port)
    return origin_hp is not None and host_hp is not None and origin_hp == host_hp


class OriginCheckMiddleware:
    """Reject mutating /bff requests whose Origin header does not match Host."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            method = str(scope.get("method", "")).upper()
            path = str(scope.get("path", ""))
            if method in ORIGIN_CHECKED_METHODS and (path == "/bff" or path.startswith("/bff/")):
                headers = Headers(scope=scope)
                origins = headers.getlist("origin")
                if origins:
                    hosts = headers.getlist("host")
                    if (
                        len(origins) != 1
                        or len(hosts) != 1
                        or not is_origin_allowed(origins[0], hosts[0])
                    ):
                        response = build_error_response(
                            status_code=403,
                            code="origin_mismatch",
                            message="Cross-site request blocked.",
                        )
                        await response(scope, receive, send)
                        return
        await self._app(scope, receive, send)
