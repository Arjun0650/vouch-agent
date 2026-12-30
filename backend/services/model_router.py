"""Provider-neutral, Gemini-first model routing for Vouch AI (AI-18).

Supports routing across:
  - local deterministic (simple/fast-path calculations, zero LLM calls)
  - Gemini Flash-Lite (lightweight / background classification & extraction)
  - Gemini Flash (primary reasoning & conversational intelligence)
  - Gemini Embeddings (permitted contextual retrieval)
  - Future optional extensions: Gemini Live, Gemma, Claude, AWS Bedrock
    (registered as unavailable until explicitly enabled and benchmarked)

Does NOT activate any live models or external network calls on its own.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from backend.services.consent import require_scoped_consent


@dataclass(frozen=True)
class ModelSelection:
    provider: str
    model: str
    tier: str
    timeout_seconds: float = 30.0
    max_retries: int = 2
    available: bool = True
    notes: str = ""


@dataclass(frozen=True)
class ModelCallOutcome:
    status: str  # ok | unavailable | timeout | rate_limit | auth_error | invalid_request | provider_error
    provider: str
    model: str
    content: Optional[str] = None
    estimated_input_tokens: int = 0
    attempts: int = 0
    retryable: bool = False
    error_message: Optional[str] = None


FUTURE_PROVIDERS = {
    "gemini_live": ("gemini_live", "gemini-live-preview", "Future benchmark-dependent voice/realtime capability."),
    "gemma": ("gemma", "gemma-3-27b-it", "Future benchmark-dependent open-weights option."),
    "claude": ("claude", "claude-sonnet-4", "Future provider-neutral Anthropic extension."),
    "bedrock": ("bedrock", "amazon.nova-pro-v1:0", "Future provider-neutral AWS Bedrock extension."),
}


def estimate_tokens(text: str) -> int:
    """Lightweight deterministic token estimator (~4 chars/token)."""
    cleaned = str(text or "")
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


def _active_provider(default_model: str) -> str:
    explicit = os.getenv("LLM_PROVIDER", "").strip().lower()
    if explicit:
        return explicit
    base_url = os.getenv("LLM_BASE_URL", "").lower()
    if "generativelanguage.googleapis.com" in base_url or "gemini" in default_model.lower():
        return "gemini"
    return "openai_compatible"


def select_model(
    tier: str = "complex",
    portal: str = "business",
    *,
    requested_provider: Optional[str] = None,
) -> ModelSelection:
    """Select the appropriate model for the query tier, task, and portal."""
    norm_tier = (tier or "complex").strip().lower()

    if requested_provider:
        key = requested_provider.strip().lower()
        if key in FUTURE_PROVIDERS:
            prov, model, note = FUTURE_PROVIDERS[key]
            enabled_flag = os.getenv(f"VOUCH_ENABLE_{key.upper()}", "false").strip().lower() in ("1", "true", "yes")
            return ModelSelection(
                provider=prov,
                model=model,
                tier=norm_tier,
                timeout_seconds=30.0,
                max_retries=1,
                available=enabled_flag,
                notes=note if not enabled_flag else "",
            )

    if norm_tier == "simple":
        return ModelSelection(
            provider="local",
            model="pandas-deterministic",
            tier=norm_tier,
            timeout_seconds=5.0,
            max_retries=0,
            available=True,
        )

    primary_model = os.getenv("LLM_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    lite_model = os.getenv("LLM_FAST_MODEL", "gemini-2.5-flash-lite").strip() or "gemini-2.5-flash-lite"
    embed_model = os.getenv("LLM_EMBED_MODEL", "gemini-embedding-001").strip() or "gemini-embedding-001"
    provider = _active_provider(primary_model)

    if norm_tier in ("lightweight", "background", "moderate"):
        return ModelSelection(
            provider=provider,
            model=lite_model,
            tier=norm_tier,
            timeout_seconds=15.0,
            max_retries=2,
            available=True,
        )
    if norm_tier == "embedding":
        return ModelSelection(
            provider="gemini" if "gemini" in embed_model.lower() else provider,
            model=embed_model,
            tier=norm_tier,
            timeout_seconds=10.0,
            max_retries=1,
            available=True,
        )
    return ModelSelection(
        provider=provider,
        model=primary_model,
        tier=norm_tier,
        timeout_seconds=30.0,
        max_retries=2,
        available=True,
    )


def classify_model_error(exc: Exception) -> tuple[str, bool]:
    """Classify provider exceptions into (status, retryable) without leaking secrets."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if isinstance(exc, TimeoutError) or "timeout" in name or "timeout" in msg:
        return "timeout", True
    if "ratelimit" in name or "429" in msg:
        return "rate_limit", True
    if "auth" in name or "401" in msg or "403" in msg:
        return "auth_error", False
    if "invalid" in name or "400" in msg or "404" in msg:
        return "invalid_request", False
    return "provider_error", True


def invoke_routed_model(
    tier: str,
    prompt: str,
    *,
    business_id: Optional[str] = None,
    portal: str = "business",
    requested_provider: Optional[str] = None,
    require_consent: bool = False,
    transport: Optional[Callable[[ModelSelection, str], str]] = None,
) -> ModelCallOutcome:
    """Execute a routed model call using an injected transport (safe for mocking).

    Fails closed when a requested provider is unavailable, no transport is
    wired, or required external_llm consent is missing/revoked.
    """
    selection = select_model(tier=tier, portal=portal, requested_provider=requested_provider)
    est_tokens = estimate_tokens(prompt)

    if require_consent and business_id:
        require_scoped_consent(business_id, "external_llm")

    if not selection.available:
        return ModelCallOutcome(
            status="unavailable",
            provider=selection.provider,
            model=selection.model,
            estimated_input_tokens=est_tokens,
            attempts=0,
            retryable=False,
            error_message=selection.notes or f"Provider '{selection.provider}' is not enabled.",
        )

    if transport is None:
        return ModelCallOutcome(
            status="unavailable",
            provider=selection.provider,
            model=selection.model,
            estimated_input_tokens=est_tokens,
            attempts=0,
            retryable=False,
            error_message="No model transport configured; live provider calls are disabled.",
        )

    attempts = 0
    last_status = "provider_error"
    last_retryable = False
    last_error = ""

    while attempts <= selection.max_retries:
        attempts += 1
        try:
            content = transport(selection, prompt)
            return ModelCallOutcome(
                status="ok",
                provider=selection.provider,
                model=selection.model,
                content=str(content),
                estimated_input_tokens=est_tokens,
                attempts=attempts,
                retryable=False,
            )
        except Exception as exc:
            last_status, last_retryable = classify_model_error(exc)
            last_error = f"{type(exc).__name__}"
            if not last_retryable:
                break

    return ModelCallOutcome(
        status=last_status,
        provider=selection.provider,
        model=selection.model,
        estimated_input_tokens=est_tokens,
        attempts=attempts,
        retryable=last_retryable,
        error_message=last_error,
    )
