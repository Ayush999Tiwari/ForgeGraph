
import asyncio
import logging
import random
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from litellm import acompletion
from litellm.types.utils import ModelResponse

from forgegraph_api.core.config import settings

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 6

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

INITIAL_RETRY_DELAY_SECONDS = 2
RATE_LIMIT_INITIAL_DELAY_SECONDS = 5
MAX_RETRY_DELAY_SECONDS = 30
MAX_PROVIDER_RETRY_AFTER_SECONDS = 300

NON_RETRYABLE_QUOTA_MARKERS = (
    "free_daily_limit",
    "free_tier_paused",
    "daily_limit_exceeded",
    "insufficient_quota",
    "quota_exceeded",
    "billing_hard_limit",
    "credit balance",
)


def get_configured_providers() -> list[str]:
    """Return primary and fallback providers without duplicates."""

    primary = settings.llm_provider.strip().lower()

    configured_fallbacks = [
        item.strip().lower()
        for item in settings.llm_fallback_providers.split(",")
        if item.strip()
    ]

    providers: list[str] = []

    for provider in [primary, *configured_fallbacks]:
        if provider not in providers:
            providers.append(provider)

    return providers


def get_provider_api_key(provider: str) -> str | None:
    """Return the configured API key for a provider."""

    key_map = {
        "openrouter": settings.openrouter_api_key,
        "cohere": settings.cohere_api_key,
        "gemini": settings.gemini_api_key,
        "groq": settings.groq_api_key,
        "vaaya": settings.vaaya_api_key,
        "runcrate": settings.runcrate_api_key,
    }

    secret = key_map.get(provider)

    if secret is None:
        return None

    return secret.get_secret_value()


def get_provider_request_config(
    provider: str,
) -> tuple[str, dict[str, Any]]:
    """Return the LiteLLM model identifier and provider settings."""

    if provider == "openrouter":
        return (
            f"openrouter/{settings.openrouter_model}",
            {
                "api_base": settings.openrouter_api_base,
            },
        )

    if provider == "cohere":
        return (
            f"openai/{settings.cohere_model}",
            {"api_base": settings.cohere_api_base},
        )

    if provider == "runcrate":
        return (
            f"openai/{settings.runcrate_model}",
            {"api_base": settings.runcrate_api_base},
        )

    if provider == "vaaya":
        return (
            f"openai/{settings.vaaya_model}",
            {"api_base": settings.vaaya_api_base},
        )

    if provider == "groq":
        return settings.groq_model, {}

    if provider == "gemini":
        return settings.llm_model, {}

    raise ValueError(f"Unsupported LLM provider: {provider}")


def get_status_code(exc: Exception) -> int | None:
    status_code = getattr(exc, "status_code", None)

    if status_code is None:
        status_code = getattr(exc, "status", None)

    try:
        return int(status_code) if status_code is not None else None
    except (TypeError, ValueError):
        return None


def get_error_text(exc: Exception) -> str:
    """Collect provider error text without logging credentials."""

    response = getattr(exc, "response", None)
    response_text = getattr(response, "text", None)
    body = getattr(exc, "body", None)

    return " ".join(
        str(value)
        for value in (response_text, body, str(exc))
        if value is not None
    ).lower()


def is_daily_quota_error(exc: Exception) -> bool:
    error_text = get_error_text(exc)

    return any(
        marker in error_text
        for marker in NON_RETRYABLE_QUOTA_MARKERS
    )


def is_retryable_error(exc: Exception) -> bool:
    # Quota and billing errors must trigger failover, not retries.
    if is_daily_quota_error(exc):
        return False

    status_code = get_status_code(exc)

    if status_code in RETRYABLE_STATUS_CODES:
        return True

    return exc.__class__.__name__ in {
        "ServiceUnavailableError",
        "RateLimitError",
        "Timeout",
        "APIConnectionError",
    }


def get_provider_retry_after(exc: Exception) -> float | None:
    """Extract provider retry guidance and log the response body."""

    response = getattr(exc, "response", None)
    headers = None

    if response is not None:
        response_text = getattr(response, "text", None)

        if response_text:
            logger.error(
                "LLM PROVIDER RESPONSE BODY: %s",
                response_text,
            )

        headers = getattr(response, "headers", None)
    else:
        headers = getattr(exc, "headers", None)

    if headers is not None:
        retry_header = (
            headers.get("Retry-After")
            or headers.get("retry-after")
        )

        if retry_header is not None:
            logger.info(
                "LLM PROVIDER RETRY AFTER: %s",
                retry_header,
            )

    retry_after = getattr(exc, "retry_after", None)

    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except (TypeError, ValueError):
            pass

    if headers:
        header_value = (
            headers.get("Retry-After")
            or headers.get("retry-after")
        )

        if header_value is not None:
            try:
                return max(0.0, float(header_value))
            except (TypeError, ValueError):
                pass

    match = re.search(
        r"retry\s+(?:in|after)\s+"
        r"(\d+(?:\.\d+)?)\s*(milliseconds?|ms|seconds?|s)",
        str(exc),
        re.IGNORECASE,
    )

    if match:
        duration = float(match.group(1))
        unit = match.group(2).lower()

        if unit in {"ms", "millisecond", "milliseconds"}:
            duration /= 1000

        return max(0.0, duration)

    return None


def get_retry_delay(
    attempt: int,
    exc: Exception,
) -> float:
    status_code = get_status_code(exc)

    if (
        status_code == 429
        or exc.__class__.__name__ == "RateLimitError"
    ):
        base_delay = RATE_LIMIT_INITIAL_DELAY_SECONDS
    else:
        base_delay = INITIAL_RETRY_DELAY_SECONDS

    exponential_delay = min(
        base_delay * (2 ** (attempt - 1)),
        MAX_RETRY_DELAY_SECONDS,
    )

    provider_delay = get_provider_retry_after(exc)

    delay = exponential_delay

    if provider_delay is not None:
        delay = max(delay, provider_delay)

    delay = min(delay, MAX_PROVIDER_RETRY_AFTER_SECONDS)

    return delay * random.uniform(0.9, 1.1)


def log_completion_diagnostics(
    response: ModelResponse,
    provider: str,
    model: str,
    attempt: int,
) -> None:
    """Log completion metadata without logging the full response."""

    choices = getattr(response, "choices", None)

    if not choices:
        logger.warning(
            "LLM returned no choices | provider=%s | model=%s "
            "| attempt=%s",
            provider,
            model,
            attempt,
        )
        return

    choice = choices[0]
    finish_reason = getattr(choice, "finish_reason", None)

    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)

    if isinstance(content, str):
        response_chars = len(content)
        response_ending = content[-120:]
    elif content is None:
        response_chars = 0
        response_ending = ""
    else:
        response_text = str(content)
        response_chars = len(response_text)
        response_ending = response_text[-120:]

    usage = getattr(response, "usage", None)

    prompt_tokens = getattr(usage, "prompt_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)

    logger.info(
        "LLM completion diagnostics | provider=%s | model=%s "
        "| attempt=%s | finish_reason=%s | prompt_tokens=%s "
        "| completion_tokens=%s | total_tokens=%s "
        "| response_chars=%s",
        provider,
        model,
        attempt,
        finish_reason,
        prompt_tokens,
        completion_tokens,
        total_tokens,
        response_chars,
    )

    if finish_reason == "length":
        logger.warning(
            "LLM response may be truncated because the output token "
            "limit was reached | provider=%s | model=%s "
            "| completion_tokens=%s",
            provider,
            model,
            completion_tokens,
        )

    if response_ending:
        logger.debug(
            "LLM response ending | provider=%s | model=%s | ending=%r",
            provider,
            model,
            response_ending,
        )


async def _request_provider(
    provider: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float,
    max_tokens: int,
    timeout: int,
    tools: list[dict[str, Any]] | None,
    tool_choice: str | dict[str, Any] | None,
) -> ModelResponse:
    """Execute one provider request with transient-error retries."""

    model, provider_config = get_provider_request_config(provider)
    api_key = get_provider_api_key(provider)

    if not api_key:
        raise ValueError(
            f"No API key configured for LLM provider: {provider}"
        )

    logger.info(
        "LLM provider request started | provider=%s | model=%s "
        "| messages=%s | max_tokens=%s | temperature=%s "
        "| timeout=%s | tools=%s",
        provider,
        model,
        len(messages),
        max_tokens,
        temperature,
        timeout,
        len(tools) if tools else 0,
    )

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await acompletion(
                model=model,
                messages=messages,
                api_key=api_key,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
                tools=tools,
                tool_choice=tool_choice,
                **provider_config,
            )
            hidden_params = getattr(response, "_hidden_params", None)
            if isinstance(hidden_params, dict):
                hidden_params["forgegraph_provider"] = provider
                hidden_params["forgegraph_model"] = model
            log_completion_diagnostics(
                response=response,
                provider=provider,
                model=model,
                attempt=attempt,
            )

            logger.info(
                "LLM provider request completed | provider=%s "
                "| model=%s | attempt=%s",
                provider,
                model,
                attempt,
            )

            return response

        except Exception as exc:
            if is_daily_quota_error(exc):
                get_provider_retry_after(exc)

                logger.warning(
                    "LLM provider quota or billing unavailable; "
                    "provider failover requested | provider=%s "
                    "| model=%s | status_code=%s | error=%s",
                    provider,
                    model,
                    get_status_code(exc),
                    exc.__class__.__name__,
                )
                raise

            retryable = is_retryable_error(exc)

            if not retryable or attempt == MAX_ATTEMPTS:
                logger.error(
                    "LLM provider request exhausted or non-retryable | "
                    "provider=%s | model=%s | attempt=%s/%s "
                    "| status_code=%s | exception=%s | message=%s",
                    provider,
                    model,
                    attempt,
                    MAX_ATTEMPTS,
                    get_status_code(exc),
                    exc.__class__.__name__,
                    str(exc),
                )
                raise

            delay = get_retry_delay(attempt, exc)

            logger.warning(
                "LLM provider request temporarily failed | "
                "provider=%s | model=%s | attempt=%s/%s "
                "| retry_in=%.2fs | status_code=%s | error=%s",
                provider,
                model,
                attempt,
                MAX_ATTEMPTS,
                delay,
                get_status_code(exc),
                exc.__class__.__name__,
            )

            await asyncio.sleep(delay)

    raise RuntimeError(
        f"LLM retry loop exited unexpectedly for provider {provider}."
    )


async def generate_completion(
    messages: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: int | None = None,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
) -> ModelResponse:
    if not messages:
        raise ValueError("Messages cannot be empty.")

    effective_temperature = (
        settings.llm_temperature
        if temperature is None
        else temperature
    )

    effective_max_tokens = (
        settings.llm_max_tokens
        if max_tokens is None
        else max_tokens
    )

    effective_timeout = (
        settings.llm_timeout_seconds
        if timeout is None
        else timeout
    )

    providers = get_configured_providers()
    unavailable: list[str] = []

    logger.info(
        "LLM request started | primary_provider=%s | providers=%s "
        "| messages=%s | max_tokens=%s | temperature=%s | timeout=%s",
        settings.llm_provider,
        providers,
        len(messages),
        effective_max_tokens,
        effective_temperature,
        effective_timeout,
    )

    for provider in providers:
        api_key = get_provider_api_key(provider)

        if not api_key:
            if provider == settings.llm_provider.strip().lower():
                raise ValueError(
                    f"No API key configured for primary LLM provider: "
                    f"{provider}"
                )

            unavailable.append(
                f"{provider}: API key not configured"
            )

            logger.warning(
                "Skipping unconfigured fallback LLM provider | provider=%s",
                provider,
            )
            continue

        try:
            return await _request_provider(
                provider,
                messages,
                temperature=effective_temperature,
                max_tokens=effective_max_tokens,
                timeout=effective_timeout,
                tools=tools,
                tool_choice=tool_choice,
            )

        except Exception as exc:
            if not is_daily_quota_error(exc):
                status_code = get_status_code(exc)
                logger.exception(
                    "LLM provider failed with a non-quota error "
                    "| provider=%s | status_code=%s",
                    provider,
                    status_code,
                    
                )
                raise

            unavailable.append(
                f"{provider}: quota or credits unavailable "
                f"(HTTP {get_status_code(exc)})"
            )

            logger.warning(
                "Switching LLM provider after quota exhaustion "
                "| failed_provider=%s",
                provider,
            )

    failure_summary = "; ".join(unavailable)

    logger.error(
        "No LLM providers available | failures=%s",
        failure_summary,
    )

    raise RuntimeError(
        "All configured LLM providers are currently unavailable. "
        f"Provider details: {failure_summary}"
    )
def extract_completion_usage(response: Any) -> dict[str, Any]:
    """Extract provider, model, token usage, cache usage, and reported cost."""

    def read(value: Any, key: str) -> Any:
        if isinstance(value, dict):
            return value.get(key)
        return getattr(value, key, None)

    usage = read(response, "usage")
    hidden = read(response, "_hidden_params")

    prompt_tokens = read(usage, "prompt_tokens")
    completion_tokens = read(usage, "completion_tokens")
    total_tokens = read(usage, "total_tokens")

    prompt_details = read(usage, "prompt_tokens_details")
    cached_tokens = (
        read(prompt_details, "cached_tokens")
        or read(prompt_details, "cache_read_input_tokens")
    )

    if cached_tokens is None:
        cached_tokens = read(usage, "cached_tokens")

    reported_cost = read(hidden, "response_cost")

    if reported_cost is None:
        reported_cost = read(usage, "cost")

    cost = None

    if reported_cost is not None:
        try:
            cost = Decimal(str(reported_cost))
        except (InvalidOperation, ValueError, TypeError):
            cost = None

    return {
        "provider": read(hidden, "forgegraph_provider"),
        "model": read(hidden, "forgegraph_model"),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_tokens,
        "cost": cost,
    }