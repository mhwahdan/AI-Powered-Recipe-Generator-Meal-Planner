from urllib.parse import urlsplit, urlunsplit


def redact_url(raw_url: str) -> str:
    """Return a URL string with any embedded password replaced by '***'."""
    try:
        parts = urlsplit(raw_url)
    except ValueError:
        return "<invalid-url>"
    if parts.password is None:
        return raw_url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    userinfo = f"{parts.username}:***" if parts.username is not None else ":***"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{userinfo}@{host}:{port}" if port is not None else f"{userinfo}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
