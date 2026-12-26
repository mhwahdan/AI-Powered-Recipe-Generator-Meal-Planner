import os

CORE_API_ENV_VARS: tuple[str, ...] = (
    "DATABASE_URL",
    "DB_HOST",
    "DB_PORT",
    "DB_NAME",
    "DB_USER",
    "APP_DB_PASSWORD",
    "DB_CONNECT_TIMEOUT",
    "GEMINI_API_KEY",
)


def clear_core_api_env() -> None:
    """Remove core API environment variables so tests ignore host shell settings."""
    for name in CORE_API_ENV_VARS:
        os.environ.pop(name, None)


clear_core_api_env()
