import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

DEFAULT_MEALDB_API_KEY = "1"  # TheMealDB's public key for development (MCP-05).
MEALDB_URL = "https://www.themealdb.com/api/json/v1"
MEALDB_TIMEOUT_SECONDS = 3.0

_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")


@dataclass(frozen=True)
class RecipeToolsSettings:
    mealdb_api_key: str = field(default=DEFAULT_MEALDB_API_KEY, repr=False)
    mealdb_url: str = field(default=MEALDB_URL, repr=False)
    timeout_seconds: float = MEALDB_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        # The key becomes part of the address, so it must not be able to change the path.
        if not _KEY_RE.fullmatch(self.mealdb_api_key):
            raise ValueError("MEALDB_API_KEY may contain only letters, digits, - and _.")


def get_recipe_tools_settings(environ: Mapping[str, str] | None = None) -> RecipeToolsSettings:
    """Load the settings of the recipe-search server from environment variables."""
    env = os.environ if environ is None else environ
    key = env.get("MEALDB_API_KEY", "").strip()
    return RecipeToolsSettings(mealdb_api_key=key or DEFAULT_MEALDB_API_KEY)
