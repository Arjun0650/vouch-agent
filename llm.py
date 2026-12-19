"""Robust communication with an OpenAI-compatible LLM endpoint.

Design goals:
- Load configuration from the project's own .env file (not the shell CWD).
- Validate configuration before making a request.
- Use separate, configurable connect/read/write/pool timeouts.
- Translate low-level HTTP failures into meaningful, categorized exceptions.
- Retry only transient failures, with a bounded attempt count and backoff.
- Log operation, duration, outcome and failure category. Never log credentials.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Anchor .env loading to this file's directory so the module behaves the same
# whether it is started from the project root, a parent folder, or by uvicorn.
PROJECT_DIR = Path(__file__).resolve().parent
ENV_PATH = PROJECT_DIR / ".env"
load_dotenv(ENV_PATH, override=False)


# --------------------------------------------------------------------------- #
# Exception hierarchy
# --------------------------------------------------------------------------- #
class LLMError(Exception):
    """Base class for all LLM-related failures."""

    category = "llm_error"


class LLMConfigurationError(LLMError):
    """Missing or invalid local configuration (.env). Not retryable."""

    category = "configuration"


class LLMAuthenticationError(LLMError):
    """HTTP 401/403: bad or unauthorized API key. Not retryable."""

    category = "authentication"


class LLMInvalidRequestError(LLMError):
    """HTTP 400/404/other 4xx: bad URL, model or payload. Not retryable."""

    category = "invalid_request"


class LLMRateLimitError(LLMError):
    """HTTP 429. Retryable."""

    category = "rate_limit"


class LLMServerError(LLMError):
    """HTTP 5xx provider-side failure. Retryable."""

    category = "provider_error"


class LLMTimeoutError(LLMError):
    """Connect/read/write/pool timeout. Retryable."""

    category = "timeout"


class LLMConnectionError(LLMError):
    """Transport / connection failure. Retryable."""

    category = "connection"


class LLMResponseError(LLMError):
    """Malformed, empty or unusable model response. Not retryable."""

    category = "malformed_response"


RETRYABLE_ERRORS = (
    LLMTimeoutError,
    LLMConnectionError,
    LLMRateLimitError,
    LLMServerError,
)


# --------------------------------------------------------------------------- #
# Configuration helpers
# --------------------------------------------------------------------------- #
def _setting(name: str, default: str = "") -> str:
    return str(os.getenv(name, default) or "").strip()


def _env_float(name: str, default: float, *, inclusive: bool = False) -> float:
    """Read a float setting. Timeouts must be > 0; temperature may be 0."""
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise LLMConfigurationError(f"{name} must be a number.") from exc
    if value < 0 or (value == 0 and not inclusive):
        raise LLMConfigurationError(
            f"{name} must be {'zero or greater' if inclusive else 'greater than zero'}."
        )
    return value


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise LLMConfigurationError(f"{name} must be an integer.") from exc
    if value < minimum:
        raise LLMConfigurationError(f"{name} must be at least {minimum}.")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _load_config() -> Dict[str, Any]:
    """Read and validate all LLM settings. Never includes the raw API key."""
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()

    missing = [
        name
        for name, value in (
            ("LLM_BASE_URL", base_url),
            ("LLM_API_KEY", api_key),
            ("LLM_MODEL", model),
        )
        if not value
    ]
    if missing:
        raise LLMConfigurationError(
            "Missing required environment variable(s): " + ", ".join(missing)
        )

    if api_key.lower() in {"your-api-key-here", "changeme", "replace-me", "none"}:
        raise LLMConfigurationError(
            "LLM_API_KEY looks like a placeholder. Set the real key in .env."
        )

    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise LLMConfigurationError(
            "LLM_BASE_URL must be an absolute http(s) URL."
        )
    if parsed.query or parsed.fragment:
        raise LLMConfigurationError(
            "LLM_BASE_URL must not contain a query string or fragment."
        )

    # Gemini OpenAI-compatible base URL:
    #   https://generativelanguage.googleapis.com/v1beta/openai/
    # The chat endpoint is therefore:
    #   https://generativelanguage.googleapis.com/v1beta/openai/chat/completions
    endpoint = base_url.rstrip("/")
    if not endpoint.lower().endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"

    return {
        "api_key": api_key,
        "model": model,
        "endpoint": endpoint,
        "timeout": httpx.Timeout(
            connect=_env_float("LLM_CONNECT_TIMEOUT", 10.0),
            read=_env_float("LLM_READ_TIMEOUT", 120.0),
            write=_env_float("LLM_WRITE_TIMEOUT", 30.0),
            pool=_env_float("LLM_POOL_TIMEOUT", 10.0),
        ),
        "max_retries": _env_int("LLM_MAX_RETRIES", 2, minimum=0),
        "retry_base_delay": _env_float("LLM_RETRY_BASE_DELAY", 1.0),
        "temperature": _env_float("LLM_TEMPERATURE", 0.2, inclusive=True),
        "trust_env": _env_bool("LLM_TRUST_ENV", True),
    }


# --------------------------------------------------------------------------- #
# Low-level HTTP seam (patched by offline tests)
# --------------------------------------------------------------------------- #
def _http_post(
    client: httpx.Client,
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
) -> httpx.Response:
    return client.post(url, headers=headers, json=payload)


def _post_or_raise(
    client: httpx.Client,
    url: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
) -> httpx.Response:
    """Perform one HTTP attempt and translate transport errors."""
    try:
        return _http_post(client, url, headers, payload)
    except (httpx.TimeoutException,) as exc:
        # ReadTimeout, ConnectTimeout, WriteTimeout and PoolTimeout all derive
        # from TimeoutException. A read timeout is the most common symptom of
        # slow LLM inference and is treated as transient.
        raise LLMTimeoutError("The LLM request timed out.") from exc
    except httpx.TransportError as exc:
        raise LLMConnectionError("Could not connect to the LLM provider.") from exc
    except httpx.HTTPError as exc:
        raise LLMConnectionError("HTTP transport error while calling the LLM.") from exc


# --------------------------------------------------------------------------- #
# Response handling
# --------------------------------------------------------------------------- #
def _status_error(status_code: int) -> LLMError:
    if status_code in (401, 403):
        return LLMAuthenticationError(
            f"LLM provider rejected the API key (HTTP {status_code}). "
            "Check LLM_API_KEY."
        )
    if status_code == 400:
        return LLMInvalidRequestError(
            "LLM provider rejected the request (HTTP 400). "
            "Check LLM_BASE_URL, LLM_MODEL and the payload."
        )
    if status_code == 404:
        return LLMInvalidRequestError(
            "LLM endpoint or model not found (HTTP 404). "
            "Check LLM_BASE_URL and LLM_MODEL."
        )
    if status_code == 429:
        return LLMRateLimitError("LLM provider rate limit reached (HTTP 429).")
    if status_code >= 500:
        return LLMServerError(
            f"LLM provider server error (HTTP {status_code})."
        )
    return LLMInvalidRequestError(
        f"LLM provider returned an unexpected HTTP {status_code}."
    )


def _extract_text(response: httpx.Response) -> str:
    """Validate an OpenAI-style chat completion response and return its text."""
    if response.status_code >= 400:
        raise _status_error(response.status_code)

    try:
        data: Any = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise LLMResponseError("LLM provider returned a non-JSON response.") from exc

    if not isinstance(data, dict):
        raise LLMResponseError("LLM response JSON was not an object.")

    if "error" in data:
        raise LLMResponseError(
            "LLM provider returned an error object in a successful response."
        )

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMResponseError("LLM response contained no choices.")

    first = choices[0]
    if not isinstance(first, dict):
        raise LLMResponseError("LLM response choice had an unexpected shape.")

    if first.get("finish_reason") == "length":
        logger.warning("LLM response was truncated (finish_reason='length').")

    message = first.get("message")
    if not isinstance(message, dict):
        raise LLMResponseError("LLM response choice had no message object.")

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise LLMResponseError("LLM response content was empty.")

    return content.strip()


# Keep model calls small. Caps are per operation and can be tightened further
# with LLM_MAX_TOKENS_<OPERATION> in the environment.
_TOKEN_CAPS = {
    "intent_classification": 80,
    "analysis_plan": 400,
    "analysis_plan_retry": 400,
    "analysis_reply": 300,
    "chitchat": 60,
}


def _max_tokens(operation: str) -> Optional[int]:
    default = _TOKEN_CAPS.get(operation)
    if default is None:
        return None
    raw = os.getenv(f"LLM_MAX_TOKENS_{operation.upper()}")
    if raw and str(raw).strip().isdigit():
        return max(32, int(raw))
    return default


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def call_llm(
    system_prompt: str,
    user_prompt: str,
    operation: str = "llm_call",
) -> str:
    """Call the configured chat-completions endpoint and return reply text.

    ``operation`` is used only for diagnostics (e.g. "classify", "reply").
    No API key, authorization header or full credential is ever logged.
    """
    config = _load_config()
    endpoint = config["endpoint"]
    headers = {
        "Authorization": f"Bearer {config['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": config["temperature"],
    }
    cap = _max_tokens(operation)
    if cap is not None:
        payload["max_tokens"] = cap

    max_attempts = config["max_retries"] + 1
    logger.info(
        "LLM request start: operation=%s model=%s endpoint=%s attempts=%d",
        operation,
        config["model"],
        endpoint,
        max_attempts,
    )

    overall_started = time.perf_counter()
    last_error: Optional[LLMError] = None

    with httpx.Client(timeout=config["timeout"], trust_env=config["trust_env"]) as client:
        for attempt in range(1, max_attempts + 1):
            attempt_started = time.perf_counter()
            try:
                response = _post_or_raise(client, endpoint, headers, payload)
                text = _extract_text(response)
            except LLMError as exc:
                last_error = exc
                retryable = isinstance(exc, RETRYABLE_ERRORS) and attempt < max_attempts
                if retryable:
                    delay = config["retry_base_delay"] * (2 ** (attempt - 1))
                    logger.warning(
                        "LLM %s attempt %d/%d failed: category=%s detail=%s; "
                        "retrying in %.2fs",
                        operation,
                        attempt,
                        max_attempts,
                        exc.category,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                logger.error(
                    "LLM %s failed after %d/%d attempt(s): category=%s detail=%s",
                    operation,
                    attempt,
                    max_attempts,
                    exc.category,
                    exc,
                )
                raise

            logger.info(
                "LLM %s succeeded: attempt=%d duration=%.2fs chars=%d",
                operation,
                attempt,
                time.perf_counter() - attempt_started,
                len(text),
            )
            return text

    # Defensive: the loop always returns or raises.
    raise last_error or LLMError("LLM call finished without a result.")


def call_fast_llm(
    system_prompt: str,
    user_prompt: str,
    operation: str = "chitchat",
) -> str:
    """Small, tightly bounded LLM call for conversational replies.

    Uses a separate lightweight model and a short timeout. No retries: a
    greeting must never hang. The caller falls back to a fixed reply on error.
    """
    config = _load_config()
    model = _setting("LLM_FAST_MODEL", "gemini-2.0-flash-lite") or "gemini-2.0-flash-lite"
    timeout = 1.5
    raw_timeout = _setting("LLM_CHITCHAT_TIMEOUT", "1.5")
    try:
        timeout = max(0.2, min(float(raw_timeout), 3.0))
    except (TypeError, ValueError):
        pass

    headers = {
        "Authorization": f"Bearer {config['api_key']}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": config["temperature"],
        "max_tokens": _max_tokens(operation) or 60,
    }
    started = time.perf_counter()
    logger.info(
        "LLM fast request start: operation=%s model=%s timeout=%.2fs",
        operation,
        model,
        timeout,
    )
    try:
        with httpx.Client(
            timeout=httpx.Timeout(connect=0.5, read=timeout, write=1.0, pool=0.5),
            trust_env=config["trust_env"],
        ) as client:
            response = _post_or_raise(client, config["endpoint"], headers, payload)
            text = _extract_text(response).strip()
        logger.info(
            "LLM fast succeeded: operation=%s duration=%.2fs chars=%d",
            operation,
            time.perf_counter() - started,
            len(text),
        )
        return text
    except LLMError as exc:
        logger.warning(
            "LLM fast failed: operation=%s category=%s duration=%.2fs",
            operation,
            exc.category,
            time.perf_counter() - started,
        )
        raise
