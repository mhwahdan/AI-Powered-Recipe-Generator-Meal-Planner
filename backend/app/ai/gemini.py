import asyncio
import contextlib
import logging
import time
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx2
from google import genai
from google.genai import types

# These Interactions API error classes are only in this private module; google.genai.errors does
# not have them. When upgrading google-genai, run the tests that exercise the real SDK against
# the fake server.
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
    GeneratedMealPlan,
    InvalidResponseReason,
    MealRecipeRequest,
)
from app.ai.prompt import (
    MEAL_PLAN_SYSTEM_INSTRUCTION,
    MEAL_RECIPE_SYSTEM_INSTRUCTION,
    RECIPE_SYSTEM_INSTRUCTION,
    build_meal_plan_response_schema,
    build_meal_plan_user_input,
    build_meal_recipe_user_input,
    build_recipe_response_schema,
    build_recipe_user_input,
    validate_and_filter_recipes,
    validate_meal_plan,
)
from app.shared.schemas import Diet, GenerateMealPlanRequest, GenerateRecipesRequest, RecipeContent

logger = logging.getLogger(__name__)

TOTAL_TIMEOUT_SECONDS = 60.0
PLAN_TOTAL_TIMEOUT_SECONDS = 120.0
MIN_ATTEMPT_SECONDS = 2.0
CONNECT_TIMEOUT_SECONDS = 5.0
MAX_TRANSIENT_RETRIES = 2
MAX_INVALID_RETRIES = 1
RETRY_DELAYS_SECONDS: tuple[float, ...] = (0.5, 1.5)
MAX_OUTPUT_TOKENS = 8192
PLAN_MAX_OUTPUT_TOKENS = 16384

# Silence the SDK warning when automatic_continuation=False hits requires_continuation.
warnings.filterwarnings(
    "ignore",
    message=r"Interaction stopped before completion \(status='requires_continuation'\)",
    category=UserWarning,
)

type _Tokens = tuple[int | None, int | None, int | None, int | None]


@dataclass(frozen=True)
class _ErrorDecision:
    outcome: str
    error: AiError
    retry_kind: str | None = None
    settings_error_status: int | None = None
    unexpected_error_type: str | None = None
    reason: InvalidResponseReason | None = None
    diet: Diet | None = None


@dataclass(frozen=True)
class _AttemptResult[T]:
    value: T | None
    tokens: _Tokens
    decision: _ErrorDecision | None


def _extract_tokens(interaction: Any) -> _Tokens:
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
    tokens: _Tokens,
    outcome: str,
    reason: InvalidResponseReason | None = None,
    diet: Diet | None = None,
) -> None:
    input_tokens, output_tokens, thought_tokens, total_tokens = tokens
    if reason is not None and diet is not None:
        logger.info(
            "Gemini call model=%s duration_ms=%d input_tokens=%s output_tokens=%s "
            "thought_tokens=%s total_tokens=%s outcome=%s reason=%s diet=%s",
            model,
            duration_ms,
            input_tokens,
            output_tokens,
            thought_tokens,
            total_tokens,
            outcome,
            reason.value,
            diet.value,
        )
    elif reason is not None:
        logger.info(
            "Gemini call model=%s duration_ms=%d input_tokens=%s output_tokens=%s "
            "thought_tokens=%s total_tokens=%s outcome=%s reason=%s",
            model,
            duration_ms,
            input_tokens,
            output_tokens,
            thought_tokens,
            total_tokens,
            outcome,
            reason.value,
        )
    else:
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


def _classify_sdk_error(exc: Exception, *, time_left: float) -> _ErrorDecision:
    """Turn an SDK or runtime exception into a safe outcome without exposing error text."""
    if isinstance(exc, TimeoutError):
        return _ErrorDecision("timeout", AiTimeoutError("Gemini request timed out."))
    if isinstance(exc, APITimeoutError):
        if time_left <= 0:
            return _ErrorDecision("timeout", AiTimeoutError("Gemini request timed out."))
        return _ErrorDecision(
            "connection_timeout",
            AiUnavailableError("Gemini service is unavailable."),
            retry_kind="transient",
        )
    if isinstance(exc, APIConnectionError):
        return _ErrorDecision(
            "connection_error",
            AiUnavailableError("Gemini service is unavailable."),
            retry_kind="transient",
        )
    if isinstance(exc, RateLimitError):
        return _ErrorDecision("rate_limited", AiUnavailableError("Gemini service is unavailable."))
    if isinstance(exc, APIStatusError):
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int) and status_code >= 500:
            return _ErrorDecision(
                f"http_{status_code}",
                AiUnavailableError("Gemini service is unavailable."),
                retry_kind="transient",
            )
        if isinstance(status_code, int) and status_code == 429:
            return _ErrorDecision(
                "rate_limited",
                AiUnavailableError("Gemini service is unavailable."),
            )
        if isinstance(status_code, int) and 400 <= status_code < 500:
            return _ErrorDecision(
                f"http_{status_code}",
                AiUnavailableError("Gemini service is unavailable."),
                settings_error_status=status_code,
            )
        return _ErrorDecision(
            "api_status_error",
            AiUnavailableError("Gemini service is unavailable."),
        )
    if isinstance(exc, APIResponseValidationError):
        return _ErrorDecision(
            "response_validation_error",
            AiInvalidResponseError("Gemini answer was unusable."),
            retry_kind="invalid",
        )
    return _ErrorDecision(
        "unexpected_error",
        AiUnavailableError("Gemini service is unavailable."),
        unexpected_error_type=type(exc).__name__,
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
        plan_total_timeout_seconds: float = PLAN_TOTAL_TIMEOUT_SECONDS,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._http_options = http_options
        self._client_factory = client_factory
        self._total_timeout_seconds = total_timeout_seconds
        self._plan_total_timeout_seconds = plan_total_timeout_seconds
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

    async def _run_attempt[T](
        self,
        client: Any,
        *,
        system_instruction: str,
        user_input: str,
        response_schema: dict[str, Any],
        parse_answer: Callable[[str], T],
        max_output_tokens: int,
        remaining: float,
        deadline: float,
    ) -> _AttemptResult[T]:
        started_at = self._clock()
        tokens: _Tokens = (None, None, None, None)
        value: T | None = None
        decision: _ErrorDecision | None = None
        sdk_timeout = httpx2.Timeout(remaining, connect=min(CONNECT_TIMEOUT_SECONDS, remaining))

        try:
            async with asyncio.timeout(remaining):
                interaction = await client.aio.interactions.create(
                    model=self._model,
                    input=user_input,
                    system_instruction=system_instruction,
                    store=False,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": response_schema,
                    },
                    generation_config={
                        "thinking_level": "low",
                        "max_output_tokens": max_output_tokens,
                    },
                    timeout=sdk_timeout,
                    automatic_continuation=False,
                )
            tokens = _extract_tokens(interaction)
            status = getattr(interaction, "status", None)
            if status != "completed":
                decision = _ErrorDecision(
                    f"incomplete:{status}",
                    AiInvalidResponseError(
                        "Gemini answer was incomplete.",
                        reason=InvalidResponseReason.CUT_OFF,
                    ),
                    retry_kind="invalid",
                    reason=InvalidResponseReason.CUT_OFF,
                )
            else:
                output_text = getattr(interaction, "output_text", None) or ""
                try:
                    value = parse_answer(output_text)
                except AiInvalidResponseError as exc:
                    decision = _ErrorDecision(
                        "invalid_response",
                        AiInvalidResponseError(
                            "Gemini answer was unusable.",
                            reason=exc.reason,
                            diet=exc.diet,
                        ),
                        retry_kind="invalid",
                        reason=exc.reason,
                        diet=exc.diet,
                    )
        except Exception as exc:
            decision = _classify_sdk_error(exc, time_left=deadline - self._clock())

        duration_ms = max(0, int((self._clock() - started_at) * 1000))
        _log_attempt(
            model=self._model,
            duration_ms=duration_ms,
            tokens=tokens,
            outcome="ok" if decision is None else decision.outcome,
            reason=None if decision is None else decision.reason,
            diet=None if decision is None else decision.diet,
        )
        if decision is not None and decision.settings_error_status is not None:
            logger.error(
                "Gemini rejected the request (HTTP %d). "
                "Check GEMINI_API_KEY and GEMINI_MODEL settings.",
                decision.settings_error_status,
            )
        if decision is not None and decision.unexpected_error_type is not None:
            logger.error(
                "Unexpected error during Gemini call (%s).", decision.unexpected_error_type
            )
        return _AttemptResult(value=value, tokens=tokens, decision=decision)

    async def _generate_structured[T](
        self,
        *,
        system_instruction: str,
        user_input: str,
        response_schema: dict[str, Any],
        parse_answer: Callable[[str], T],
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> T:
        deadline = self._clock() + timeout_seconds
        transient_retries_used = 0
        invalid_retries_used = 0
        attempt = 0
        result_value: T | None = None
        terminal_error: AiError | None = None

        # Keep the genai.Client in a local variable for the whole generation so GC cannot close it.
        client = self._create_client()
        try:
            while True:
                remaining = deadline - self._clock()
                if remaining <= 0 or (attempt > 0 and remaining < MIN_ATTEMPT_SECONDS):
                    terminal_error = AiTimeoutError("Gemini request timed out.")
                    break

                attempt += 1
                result = await self._run_attempt(
                    client,
                    system_instruction=system_instruction,
                    user_input=user_input,
                    response_schema=response_schema,
                    parse_answer=parse_answer,
                    max_output_tokens=max_output_tokens,
                    remaining=remaining,
                    deadline=deadline,
                )
                if result.decision is None and result.value is not None:
                    result_value = result.value
                    break

                decision = result.decision or _ErrorDecision(
                    "error",
                    AiUnavailableError("Gemini service is unavailable."),
                )
                retry_delay: float | None = None
                if (
                    decision.retry_kind == "transient"
                    and transient_retries_used < MAX_TRANSIENT_RETRIES
                ):
                    retry_delay = self._retry_delay(transient_retries_used)
                    transient_retries_used += 1
                elif (
                    decision.retry_kind == "invalid" and invalid_retries_used < MAX_INVALID_RETRIES
                ):
                    retry_delay = self._retry_delay(invalid_retries_used)
                    invalid_retries_used += 1

                if retry_delay is None:
                    terminal_error = decision.error
                    break
                if deadline - self._clock() - retry_delay < MIN_ATTEMPT_SECONDS:
                    terminal_error = AiTimeoutError("Gemini request timed out.")
                    break
                await self._sleep(retry_delay)
        finally:
            await _close_client(client)

        if result_value is not None:
            return result_value
        # Raised outside every except block so __cause__ and __context__ are both None.
        raise terminal_error or AiUnavailableError("Gemini service is unavailable.")

    async def generate_recipes(
        self, request: GenerateRecipesRequest | MealRecipeRequest
    ) -> list[RecipeContent]:
        if isinstance(request, MealRecipeRequest):
            system_instruction = MEAL_RECIPE_SYSTEM_INSTRUCTION
            user_input = build_meal_recipe_user_input(request)
        else:
            system_instruction = RECIPE_SYSTEM_INSTRUCTION
            user_input = build_recipe_user_input(request)
        return await self._generate_structured(
            system_instruction=system_instruction,
            user_input=user_input,
            response_schema=build_recipe_response_schema(request.count),
            parse_answer=lambda text: validate_and_filter_recipes(text, request),
            timeout_seconds=self._total_timeout_seconds,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )

    async def generate_meal_plan(self, request: GenerateMealPlanRequest) -> GeneratedMealPlan:
        return await self._generate_structured(
            system_instruction=MEAL_PLAN_SYSTEM_INSTRUCTION,
            user_input=build_meal_plan_user_input(request),
            response_schema=build_meal_plan_response_schema(),
            parse_answer=lambda text: validate_meal_plan(text, request),
            timeout_seconds=self._plan_total_timeout_seconds,
            max_output_tokens=PLAN_MAX_OUTPUT_TOKENS,
        )
