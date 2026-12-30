"""Controlled document, invoice, and voice processing interfaces (AI-14).

Uses synthetic/mocked providers only. Never activates paid external APIs or
transmits real business data. Includes context minimization, sensitive-data
redaction, consent gating, and usage accounting hooks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from backend.services.consent import require_scoped_consent
from backend.services.usage import usage_tracker

MAX_DOC_BYTES = 15 * 1024 * 1024  # 15 MB
ALLOWED_DOC_MIME = {"application/pdf", "image/png", "image/jpeg", "text/plain", "text/csv"}
ALLOWED_AUDIO_MIME = {"audio/wav", "audio/mpeg", "audio/mp4", "audio/webm"}

_SECRET_PATTERNS = (
    re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{4}\b"),  # card-like 16-digit PAN
    re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"),  # Indian PAN identifier
    re.compile(r"(?i)(api[_-]?key|bearer|secret|password)\s*[:=]\s*\S+"),
)


def redact_sensitive_text(text: str, max_chars: int = 4000) -> str:
    """Minimize context length and redact obvious sensitive tokens/IDs."""
    cleaned = str(text or "")
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned[:max_chars]


@dataclass(frozen=True)
class ExtractionResult:
    status: str  # draft_extracted | unavailable
    kind: str  # document | invoice | voice
    fields: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    requires_human_review: bool = True


def _validate_upload(mime_type: str, data: bytes, allowed: set[str], max_bytes: int) -> None:
    if mime_type not in allowed:
        raise ValueError(f"Unsupported MIME type: {mime_type}")
    if not data:
        raise ValueError("Uploaded payload is empty.")
    if len(data) > max_bytes:
        raise ValueError(f"Payload exceeds maximum allowed size ({max_bytes} bytes).")


def extract_document_draft(
    business_id: str,
    portal: str,
    filename: str,
    mime_type: str,
    data: bytes,
    *,
    extractor: Optional[Callable[[str, str, bytes], Dict[str, Any]]] = None,
    idempotency_key: Optional[str] = None,
) -> ExtractionResult:
    """Validate and extract a draft document payload under scoped consent and quota."""
    _validate_upload(mime_type, data, ALLOWED_DOC_MIME, MAX_DOC_BYTES)
    require_scoped_consent(business_id, "document_processing")
    usage_tracker.check_and_increment(business_id, portal, idempotency_key=idempotency_key, model="doc-extract")

    if extractor is None:
        return ExtractionResult(
            status="unavailable",
            kind="document",
            warnings=["No external document/OCR extractor is activated in this environment."],
        )

    raw_fields = extractor(filename, mime_type, data)
    if not isinstance(raw_fields, dict):
        raise ValueError("Extractor returned malformed non-dict output.")

    sanitized = {
        str(k): redact_sensitive_text(str(v), max_chars=500) if isinstance(v, str) else v
        for k, v in raw_fields.items()
    }
    return ExtractionResult(
        status="draft_extracted",
        kind="document",
        fields=sanitized,
        requires_human_review=True,
    )


def transcribe_voice_draft(
    business_id: str,
    portal: str,
    mime_type: str,
    data: bytes,
    *,
    transcriber: Optional[Callable[[str, bytes], str]] = None,
    idempotency_key: Optional[str] = None,
) -> ExtractionResult:
    """Validate and transcribe voice input to a redacted draft note under consent and quota."""
    _validate_upload(mime_type, data, ALLOWED_AUDIO_MIME, MAX_DOC_BYTES)
    require_scoped_consent(business_id, "document_processing")
    usage_tracker.check_and_increment(business_id, portal, idempotency_key=idempotency_key, model="voice-stt")

    if transcriber is None:
        return ExtractionResult(
            status="unavailable",
            kind="voice",
            warnings=["No external voice transcription provider is activated in this environment."],
        )

    raw_text = transcriber(mime_type, data)
    return ExtractionResult(
        status="draft_extracted",
        kind="voice",
        fields={"transcript": redact_sensitive_text(raw_text, max_chars=2000)},
        requires_human_review=True,
    )
