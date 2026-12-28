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
    "GEMINI_MODEL",
    "DAILY_GENERATION_LIMIT",
    "DEMO_DAILY_GENERATION_LIMIT",
    "REDIS_URL",
    "RECIPE_TOOLS_URL",
    "SAMPLE_PLAN_DELAY_SECONDS",
)

BFF_ENV_VARS: tuple[str, ...] = (
    "REDIS_URL",
    "API_URL",
    "AUTH_URL",
    "COOKIE_SECURE",
    "DEMO_ACCOUNT_ENABLED",
    "DEMO_PASSWORD",
)

RECIPE_TOOLS_ENV_VARS: tuple[str, ...] = ("MEALDB_API_KEY",)


def clear_core_api_env() -> None:
    """Remove core API environment variables so tests ignore host shell settings."""
    for name in CORE_API_ENV_VARS:
        os.environ.pop(name, None)


def clear_bff_env() -> None:
    """Remove BFF environment variables so tests ignore host shell settings."""
    for name in BFF_ENV_VARS:
        os.environ.pop(name, None)


def clear_recipe_tools_env() -> None:
    """Remove recipe-search environment variables so tests ignore host shell settings."""
    for name in RECIPE_TOOLS_ENV_VARS:
        os.environ.pop(name, None)


clear_core_api_env()
clear_bff_env()
clear_recipe_tools_env()
