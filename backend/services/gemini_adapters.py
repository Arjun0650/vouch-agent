"""AI-20 Gemini-first provider adapters (mocked/offline-ready, server-only creds).

Supports configurable model IDs via environment variables:
  - GEMINI_FLASH_LITE_MODEL (default: gemini-2.5-flash-lite)
  - GEMINI_FLASH_MODEL      (default: gemini-2.5-flash)
  - GEMINI_EMBED_MODEL      (default: gemini-embedding-001)
  - GEMINI_TIER             (default: paid; 'free' blocks customer financial data)
  - GEMINI_API_KEY          (server-only, never logged or returned)

Claude, AWS Bedrock, Gemini Live, and Gemma remain optional and inactive.
Does NOT execute live external requests unless an explicit transport is injected.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

from backend.services.consent import require_scoped_consent
from backend.services.model_router import classify_model_error, estimate_tokens
from backend.services.processing import redact_sensitive_text

# Conservative indicative pricing (USD per 1M tokens) for estimation only.
INDICATIVE_PRICE_PER_1M: Dict[str, tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-embedding-001": (0.15, 0.00),
}


class FreeTierDataPolicyError(PermissionError):
    """Raised when customer financial data is routed to a free-tier endpoint."""


@dataclass(frozen=True)
class GeminiAdapterResponse:
    status: str  # ok | unavailable | timeout | rate_limit | auth_error | invalid_request | provider_error | cancelled
    model: str
    content: Optional[str] = None
    structured: Optional[Dict[str, Any]] = None
    embedding: Optional[List[float]] = None
    chunks: List[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    attempts: int = 0
    retryable: bool = False
    error_code: Optional[str] = None


def configured_gemini_model(role: str) -> str:
    if role == "flash_lite":
        return os.getenv("GEMINI_FLASH_LITE_MODEL", "gemini-2.5-flash-lite").strip() or "gemini-2.5-flash-lite"
    if role == "embedding":
        return os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001").strip() or "gemini-embedding-001"
    return os.getenv("GEMINI_FLASH_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"


def _has_server_key() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _is_free_tier() -> bool:
    return os.getenv("GEMINI_TIER", "paid").strip().lower() == "free"


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int = 0) -> float:
    in_price, out_price = INDICATIVE_PRICE_PER_1M.get(model, (0.30, 2.50))
    return round((input_tokens * in_price + output_tokens * out_price) / 1_000_000.0, 8)


def _enforce_policies(
    business_id: Optional[str],
    *,
    require_consent: bool,
    contains_financial_data: bool,
) -> None:
    if contains_financial_data and _is_free_tier():
        raise FreeTierDataPolicyError(
            "Real customer financial data cannot be sent to a free-tier model endpoint."
        )
    if require_consent and business_id:
        require_scoped_consent(business_id, "external_llm")


class _BaseGeminiAdapter:
    role: str = "flash"
    default_timeout: float = 30.0
    default_retries: int = 2

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        max_retries: Optional[int] = None,
        transport: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self.model = model or configured_gemini_model(self.role)
        self.timeout_seconds = timeout_seconds if timeout_seconds is not None else self.default_timeout
        self.max_retries = max_retries if max_retries is not None else self.default_retries
        self._transport = transport

    def _run_with_retries(
        self,
        payload: Dict[str, Any],
        *,
        input_tokens: int,
        cancelled: bool = False,
        stream_transport: Optional[Callable[[Dict[str, Any]], Iterable[str]]] = None,
    ) -> GeminiAdapterResponse:
        if cancelled:
            return GeminiAdapterResponse(
                status="cancelled",
                model=self.model,
                input_tokens=input_tokens,
                retryable=False,
                error_code="cancelled",
            )
        if not _has_server_key():
            return GeminiAdapterResponse(
                status="unavailable",
                model=self.model,
                input_tokens=input_tokens,
                retryable=False,
                error_code="missing_server_key",
            )
        if self._transport is None and stream_transport is None:
            return GeminiAdapterResponse(
                status="unavailable",
                model=self.model,
                input_tokens=input_tokens,
                retryable=False,
                error_code="transport_disabled",
            )

        attempts = 0
        last_status = "provider_error"
        last_retryable = False
        while attempts <= max(0, self.max_retries):
            attempts += 1
            try:
                if stream_transport is not None:
                    chunks = [str(c) for c in stream_transport(payload)]
                    joined = "".join(chunks)
                    out_tok = estimate_tokens(joined)
                    return GeminiAdapterResponse(
                        status="ok",
                        model=self.model,
                        content=joined,
                        chunks=chunks,
                        input_tokens=input_tokens,
                        output_tokens=out_tok,
                        estimated_cost_usd=estimate_cost_usd(self.model, input_tokens, out_tok),
                        attempts=attempts,
                    )
                assert self._transport is not None
                raw = self._transport(payload)
                content = raw.get("text")
                structured = raw.get("structured")
                embedding = raw.get("embedding")
                out_tok = estimate_tokens(str(content or structured or ""))
                return GeminiAdapterResponse(
                    status="ok",
                    model=self.model,
                    content=str(content) if content is not None else None,
                    structured=structured if isinstance(structured, dict) else None,
                    embedding=list(embedding) if isinstance(embedding, list) else None,
                    input_tokens=input_tokens,
                    output_tokens=out_tok,
                    estimated_cost_usd=estimate_cost_usd(self.model, input_tokens, out_tok),
                    attempts=attempts,
                )
            except Exception as exc:
                last_status, last_retryable = classify_model_error(exc)
                if not last_retryable:
                    break

        return GeminiAdapterResponse(
            status=last_status,
            model=self.model,
            input_tokens=input_tokens,
            attempts=attempts,
            retryable=last_retryable,
            error_code=last_status,
        )


class GeminiFlashLiteAdapter(_BaseGeminiAdapter):
    role = "flash_lite"
    default_timeout = 15.0
    default_retries = 2

    def generate(
        self,
        prompt: str,
        *,
        business_id: Optional[str] = None,
        require_consent: bool = True,
        contains_financial_data: bool = False,
        cancelled: bool = False,
    ) -> GeminiAdapterResponse:
        _enforce_policies(business_id, require_consent=require_consent, contains_financial_data=contains_financial_data)
        safe_prompt = redact_sensitive_text(prompt, max_chars=4000)
        return self._run_with_retries(
            {"model": self.model, "prompt": safe_prompt, "timeout_seconds": self.timeout_seconds},
            input_tokens=estimate_tokens(safe_prompt),
            cancelled=cancelled,
        )


class GeminiFlashAdapter(_BaseGeminiAdapter):
    role = "flash"
    default_timeout = 30.0
    default_retries = 2

    def generate(
        self,
        prompt: str,
        *,
        business_id: Optional[str] = None,
        require_consent: bool = True,
        contains_financial_data: bool = False,
        response_schema: Optional[Dict[str, Any]] = None,
        cancelled: bool = False,
    ) -> GeminiAdapterResponse:
        _enforce_policies(business_id, require_consent=require_consent, contains_financial_data=contains_financial_data)
        safe_prompt = redact_sensitive_text(prompt, max_chars=8000)
        payload: Dict[str, Any] = {
            "model": self.model,
            "prompt": safe_prompt,
            "timeout_seconds": self.timeout_seconds,
        }
        if response_schema is not None:
            payload["response_schema"] = response_schema
        return self._run_with_retries(
            payload,
            input_tokens=estimate_tokens(safe_prompt),
            cancelled=cancelled,
        )

    def stream(
        self,
        prompt: str,
        *,
        stream_transport: Callable[[Dict[str, Any]], Iterable[str]],
        business_id: Optional[str] = None,
        require_consent: bool = True,
        contains_financial_data: bool = False,
        cancelled: bool = False,
    ) -> GeminiAdapterResponse:
        _enforce_policies(business_id, require_consent=require_consent, contains_financial_data=contains_financial_data)
        safe_prompt = redact_sensitive_text(prompt, max_chars=8000)
        return self._run_with_retries(
            {"model": self.model, "prompt": safe_prompt, "stream": True, "timeout_seconds": self.timeout_seconds},
            input_tokens=estimate_tokens(safe_prompt),
            cancelled=cancelled,
            stream_transport=stream_transport,
        )


class GeminiEmbeddingAdapter(_BaseGeminiAdapter):
    role = "embedding"
    default_timeout = 10.0
    default_retries = 1

    def embed(
        self,
        text: str,
        *,
        business_id: Optional[str] = None,
        require_consent: bool = True,
        contains_financial_data: bool = False,
        cancelled: bool = False,
    ) -> GeminiAdapterResponse:
        _enforce_policies(business_id, require_consent=require_consent, contains_financial_data=contains_financial_data)
        safe_text = redact_sensitive_text(text, max_chars=4000)
        return self._run_with_retries(
            {"model": self.model, "text": safe_text, "timeout_seconds": self.timeout_seconds},
            input_tokens=estimate_tokens(safe_text),
            cancelled=cancelled,
        )
