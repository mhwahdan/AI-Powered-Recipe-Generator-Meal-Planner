import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
from google import genai
from google.genai import types
from google.genai._interactions import (
    APIConnectionError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    RateLimitError,
)

from app.ai.interface import (
    AiError,
    AiInvalidResponseError,
    AiTimeoutError,
    AiUnavailableError,
)
from app.ai.prompt import (
    RECIPE_SYSTEM_INSTRUCTION,
    build_recipe_response_schema,
    build_recipe_user_input,
    validate_and_filter_recipes,
)
from app.shared.schemas import GenerateRecipesRequest, RecipeContent

logger = logging.getLogger(__name__)

TOTAL_TIMEOUT_SECONDS = 60.0
MIN_ATTEMPT_SECONDS = 2.0
CONNECT_TIMEOUT_SECONDS = 5.0
MAX_TRANSIENT_RETRIES = 2
MAX_INVALID_RETRIES = 1
RETRY_DELAYS_SECONDS: tuple[float, ...] = (0.5, 1.5)
MAX_OUTPUT_TOKENS = 4096


def _extract_tokens(interaction: Any) -> tuple[int | None, int | None, int | None, int | None]:
    usage = getattr(interaction, "usage", None)
    if usage is None:
        return (None, None, None, None)
    return (
        getattr(usage, "total_input_tokens", None),
        getattr(usage, "total_output_tokens", None),
        getattr(usage, "total_thought_tokens", None),
        getattr(usage, "total_tokens", None),
    )


def _log_attempt(
    *,
    model: str,
    duration_ms: int,
    tokens: tuple[int | None, int | None, int | None, int | None],
    outcome: str,
) -> None:
    input_tokens, output_tokens, thought_tokens, total_tokens = tokens
    logger.info(
        "Gemini call model=%s duration_ms=%d input_tokens=%s output_tokens=%s "
        "thought_tokens=%s total_tokens=%s outcome=%s",
        model,
        duration_ms,
        input_tokens,
        output_tokens,
        thought_tokens,
        total_tokens,
        outcome,
    )


async def _close_client(client: Any) -> None:
    aio = getattr(client, "aio", None)
    if aio is not None:
        aclose = getattr(aio, "aclose", None)
        if callable(aclose):
            with contextlib.suppress(Exception):
                await aclose()
    close = getattr(client, "close", None)
    if callable(close):
        with contextlib.suppress(Exception):
            close()


class GeminiRecipeGenerator:
    """Calls Gemini's Interactions API with strict timeout, retry, and privacy safeguards."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        http_options: types.HttpOptions | None = None,
        client_factory: Callable[[], Any] | None = None,
        total_timeout_seconds: float = TOTAL_TIMEOUT_SECONDS,
        min_attempt_seconds: float = MIN_ATTEMPT_SECONDS,
        connect_timeout_seconds: float = CONNECT_TIMEOUT_SECONDS,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._http_options = http_options
        self._client_factory = client_factory
        self._total_timeout_seconds = total_timeout_seconds
        self._min_attempt_seconds = min_attempt_seconds
        self._connect_timeout_seconds = connect_timeout_seconds
        self._clock = time.monotonic if clock is None else clock
        self._sleep = asyncio.sleep if sleep is None else sleep

    def _create_client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        retry_off = types.HttpRetryOptions(attempts=1)
        if self._http_options is not None:
            resolved_options = self._http_options.model_copy(update={"retry_options": retry_off})
        else:
            resolved_options = types.HttpOptions(retry_options=retry_off)
        return genai.Client(api_key=self._api_key, http_options=resolved_options)

    def _retry_delay(self, retry_index: int) -> float:
        if retry_index < len(RETRY_DELAYS_SECONDS):
            return RETRY_DELAYS_SECONDS[retry_index]
        return RETRY_DELAYS_SECONDS[-1]

    async def generate_recipes(self, request: GenerateRecipesRequest) -> list[RecipeContent]:
        user_input = build_recipe_user_input(request)
        response_schema = build_recipe_response_schema(request.count)
        deadline = self._clock() + self._total_timeout_seconds

        transient_retries_used = 0
        invalid_retries_used = 0
        attempt = 0
        terminal_error: AiError | None = None
        recipes: list[RecipeContent] | None = None

        # Keep the genai.Client in a local variable for the whole generation so GC cannot close it.
        client = self._create_client()
        try:
            while True:
                remaining = deadline - self._clock()
                if remaining <= 0 or (attempt > 0 and remaining < self._min_attempt_seconds):
                    terminal_error = AiTimeoutError("Gemini request timed out.")
                    break

                attempt += 1
                started_at = self._clock()
                tokens: tuple[int | None, int | None, int | None, int | None] = (
                    None,
                    None,
                    None,
                    None,
                )
                outcome = "error"
                retry_kind: str | None = None
                settings_error_status: int | None = None
                attempt_error: AiError | None = None

                sdk_timeout = httpx2.Timeout(
                    remaining,
                    connect=min(self._connect_timeout_seconds, remaining),
                )

                try:
                    async with asyncio.timeout(remaining):
                        interaction = await client.aio.interactions.create(
                            model=self._model,
                            input=user_input,
                            system_instruction=RECIPE_SYSTEM_INSTRUCTION,
                            store=False,
                            response_format={
                                "type": "text",
                                "mime_type": "application/json",
                                "schema": response_schema,
                            },
                            generation_config={
                                "thinking_level": "low",
                                "max_output_tokens": MAX_OUTPUT_TOKENS,
                            },
                            timeout=sdk_timeout,
                            automatic_continuation=False,
                        )
                    tokens = _extract_tokens(interaction)
                    status = getattr(interaction, "status", None)
                    if status != "completed":
                        outcome = f"incomplete:{status}"
                        retry_kind = "invalid"
                        attempt_error = AiInvalidResponseError("Gemini answer was incomplete.")
                    else:
                        output_text = getattr(interaction, "output_text", None) or ""
                        try:
                            recipes = validate_and_filter_recipes(output_text, request)
                            outcome = "ok"
                        except AiInvalidResponseError:
                            outcome = "invalid_response"
                            retry_kind = "invalid"
                            attempt_error = AiInvalidResponseError("Gemini answer was unusable.")
                except TimeoutError:
                    outcome = "timeout"
                    attempt_error = AiTimeoutError("Gemini request timed out.")
                except APITimeoutError:
                    if deadline - self._clock() <= 0:
                        outcome = "timeout"
                        attempt_error = AiTimeoutError("Gemini request timed out.")
                    else:
                        outcome = "connection_timeout"
                        retry_kind = "transient"
                        attempt_error = AiUnavailableError("Gemini service is unavailable.")
                except APIConnectionError:
                    outcome = "connection_error"
                    retry_kind = "transient"
                    attempt_error = AiUnavailableError("Gemini service is unavailable.")
                except RateLimitError:
                    outcome = "rate_limited"
                    attempt_error = AiUnavailableError("Gemini service is unavailable.")
                except APIStatusError as exc:
                    status_code = getattr(exc, "status_code", None)
                    if isinstance(status_code, int) and status_code >= 500:
                        outcome = f"http_{status_code}"
                        retry_kind = "transient"
                        attempt_error = AiUnavailableError("Gemini service is unavailable.")
                    elif isinstance(status_code, int) and status_code == 429:
                        outcome = "rate_limited"
                        attempt_error = AiUnavailableError("Gemini service is unavailable.")
                    elif isinstance(status_code, int) and 400 <= status_code < 500:
                        outcome = f"http_{status_code}"
                        settings_error_status = status_code
                        attempt_error = AiUnavailableError("Gemini service is unavailable.")
                    else:
                        outcome = "api_status_error"
                        attempt_error = AiUnavailableError("Gemini service is unavailable.")
                except APIResponseValidationError:
                    outcome = "response_validation_error"
                    retry_kind = "invalid"
                    attempt_error = AiInvalidResponseError("Gemini answer was unusable.")
                except Exception:
                    outcome = "unexpected_error"
                    attempt_error = AiUnavailableError("Gemini service is unavailable.")

                duration_ms = max(0, int((self._clock() - started_at) * 1000))
                _log_attempt(
                    model=self._model,
                    duration_ms=duration_ms,
                    tokens=tokens,
                    outcome=outcome,
                )
                if settings_error_status is not None:
                    logger.error(
                        "Gemini rejected the request (HTTP %d). "
                        "Check GEMINI_API_KEY and GEMINI_MODEL settings.",
                        settings_error_status,
                    )

                if recipes is not None:
                    break

                if retry_kind == "transient" and transient_retries_used < MAX_TRANSIENT_RETRIES:
                    delay = self._retry_delay(transient_retries_used)
                    transient_retries_used += 1
                    if deadline - self._clock() - delay < self._min_attempt_seconds:
                        terminal_error = AiTimeoutError("Gemini request timed out.")
                        break
                    await self._sleep(delay)
                    continue

                if retry_kind == "invalid" and invalid_retries_used < MAX_INVALID_RETRIES:
                    delay = self._retry_delay(invalid_retries_used)
                    invalid_retries_used += 1
                    if deadline - self._clock() - delay < self._min_attempt_seconds:
                        terminal_error = AiTimeoutError("Gemini request timed out.")
                        break
                    await self._sleep(delay)
                    continue

                terminal_error = attempt_error or AiUnavailableError(
                    "Gemini service is unavailable."
                )
                break
        finally:
            await _close_client(client)

        if recipes is not None:
            return recipes
        # Raised outside every except block so __cause__ and __context__ are both None.
        raise terminal_error or AiUnavailableError("Gemini service is unavailable.")
