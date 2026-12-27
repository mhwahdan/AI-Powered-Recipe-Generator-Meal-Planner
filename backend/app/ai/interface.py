from typing import Protocol

from app.shared.schemas import GenerateRecipesRequest, RecipeContent


class AiError(Exception):
    """Base error raised when recipe generation fails."""


class AiUnavailableError(AiError):
    """Raised when the AI service is unreachable, rate-limited, or misconfigured."""


class AiInvalidResponseError(AiError):
    """Raised when the AI service returns an unusable or incomplete answer."""


class AiTimeoutError(AiError):
    """Raised when recipe generation exceeds the total time budget."""


class RecipeGenerator(Protocol):
    async def generate_recipes(self, request: GenerateRecipesRequest) -> list[RecipeContent]: ...
