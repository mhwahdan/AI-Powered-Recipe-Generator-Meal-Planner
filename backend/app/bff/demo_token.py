import logging
import sys
from collections.abc import Mapping

from app.bff.auth import DemoAuthError, authenticate_demo_user
from app.bff.clients import AuthClient
from app.bff.settings import BffSettings, get_bff_settings
from app.shared.errors import AppError


def fetch_demo_access_token(settings: BffSettings) -> str:
    """Sign in as the demo user without creating a Redis session and return its access token."""
    with AuthClient(
        settings.auth_url,
        timeout_seconds=settings.auth_timeout_seconds,
    ) as auth_client:
        session = authenticate_demo_user(
            auth_client,
            demo_account_enabled=settings.demo_account_enabled,
            demo_password=settings.demo_password,
        )
    return session.access_token


def main(environ: Mapping[str, str] | None = None) -> int:
    try:
        try:
            settings = get_bff_settings(environ)
        except ValueError as exc:
            print(f"Demo token failed: {exc}", file=sys.stderr)
            return 1
        token = fetch_demo_access_token(settings)
    except DemoAuthError as exc:
        print(f"Demo token failed: {exc.reason}", file=sys.stderr)
        return 1
    except AppError as exc:
        print(f"Demo token failed: {exc.message}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Demo token failed with unexpected error: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(token)
    return 0


if __name__ == "__main__":
    logging.basicConfig(handlers=[logging.NullHandler()], force=True)
    sys.exit(main())
