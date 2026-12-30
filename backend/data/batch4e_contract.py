"""Batch 4E contract-compatible client foundations for Vouch AI (AI-17).

Authoritative source: BATCH4E_AI_CONTRACT.md & batch4e_contract.json
Main backend checkpoint: c21dc03f4ec1b7a8ada3a4d31635c415cf176e34

Implements transport-independent validation and mocked-transport HTTP clients for:
  - POST /api/ai/v2/financial-read
  - POST /api/ai/v1/drafts/prepare

No live connectivity, no dependency installs, no autonomous financial actions,
and fail-closed behaviour whenever authoritative consent is unavailable.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

FINANCIAL_READ_PATH = "/api/ai/v2/financial-read"
DRAFTS_PREPARE_PATH = "/api/ai/v1/drafts/prepare"
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_SOURCE_ROWS = 10_000
MAX_PAGE_LIMIT = 100

_PAISE_RE = re.compile(r"^-?\d+$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CANONICAL_KIND_ALIASES: Dict[str, str] = {
    "vendors": "suppliers",
    "sales_invoices": "invoices",
}

EXTERNAL_KIND_FIELDS: Dict[str, Tuple[str, ...]] = {
    "projects": ("name", "status"),
    "customers": ("name",),
    "suppliers": ("name",),
    "vendors": ("name",),
    "invoices": ("number", "date", "dueDate", "customerId", "status", "totalPaise", "outstandingPaise"),
    "sales_invoices": ("number", "date", "dueDate", "customerId", "status", "totalPaise", "outstandingPaise"),
    "purchase_bills": ("number", "date", "dueDate", "supplierId", "status", "totalPaise", "outstandingPaise"),
    "expenses": ("date", "status", "amountPaise", "journalId"),
    "payments": ("direction", "date", "amountPaise", "voidedAt"),
    "journals": ("number", "date", "status", "sourceType", "reversalOf"),
    "general_ledger": ("entryId", "accountId", "date", "description", "debitPaise", "creditPaise"),
    "trial_balance": ("accountId", "code", "name", "accountType", "debitPaise", "creditPaise", "balancePaise"),
    "profit_and_loss": ("accountId", "name", "category", "amountPaise"),
    "balance_sheet": ("accountId", "name", "category", "amountPaise"),
    "cash_flow": ("category", "name", "amountPaise"),
    "budgets": ("projectId", "category", "amountPaise"),
    "milestones": ("projectId", "title", "status", "dueDate", "amountPaise"),
    "commitments": ("projectId", "status", "amountPaise"),
    "quotations": ("projectId", "number", "status", "contractPaise", "estimatedCostPaise"),
    "purchase_orders": ("projectId", "number", "status", "totalPaise", "currency"),
    "expenditure_requests": ("number", "projectId", "categoryAccountId", "status", "amountPaise"),
    "bank_transactions": ("date", "description", "amountPaise", "currency", "reconciliationStatus"),
}

PERIOD_REQUIRED_KINDS = {
    "general_ledger",
    "trial_balance",
    "profit_and_loss",
    "balance_sheet",
    "cash_flow",
}

SIGNED_PAISE_FIELDS: Dict[str, set[str]] = {
    "trial_balance": {"balancePaise"},
    "profit_and_loss": {"amountPaise"},
    "balance_sheet": {"amountPaise"},
    "cash_flow": {"amountPaise"},
    "bank_transactions": {"amountPaise"},
}

ALLOWED_REVIEW_FLAGS = {
    "verify_amounts",
    "verify_tax",
    "verify_counterparty",
    "verify_source",
}

ALLOWED_COMMUNICATION_KINDS = {
    "customer_payment_reminder",
    "quotation_draft",
    "supplier_message",
    "project_update",
    "ca_document_request",
    "financial_summary",
}

ALLOWED_STRUCTURED_ACTION_KINDS = {
    "project_estimate",
    "quotation",
    "expenditure",
    "document_extraction",
    "communication",
    "sales_invoice",
    "purchase_bill",
    "journal",
}

ALLOWED_DRAFT_KINDS = ALLOWED_STRUCTURED_ACTION_KINDS | {"voice_derived"}
ALLOWED_TAX_MODES = {"none", "intra", "inter"}
ALLOWED_READ_ERROR_CODES = {
    "invalid_request",
    "invalid_source",
    "stale_cursor",
    "unavailable",
    "timeout",
    "cancelled",
}
ALLOWED_DRAFT_ERROR_CODES = {"invalid_request", "idempotency_conflict", "unavailable"}


class ContractValidationError(ValueError):
    """Raised when a Batch 4E request or response violates the contract."""

    def __init__(self, message: str, code: str = "invalid_source") -> None:
        super().__init__(message)
        self.code = code


class AuthoritativeConsentUnavailableError(RuntimeError):
    """Raised when authoritative consent cannot be verified (fail closed)."""


def canonical_kind(kind: str) -> str:
    if kind not in EXTERNAL_KIND_FIELDS:
        raise ContractValidationError(f"Unsupported ExternalKind: {kind!r}", code="invalid_request")
    return CANONICAL_KIND_ALIASES.get(kind, kind)


def parse_paise_str(
    value: Any,
    *,
    allow_negative: bool = False,
    allow_null: bool = True,
    field_name: str = "amountPaise",
) -> Optional[int]:
    """Strictly parse a Batch 4E minor-unit decimal integer string into Python int."""
    if value is None:
        if allow_null:
            return None
        raise ContractValidationError(f"Field '{field_name}' must not be null.")
    if isinstance(value, bool) or not isinstance(value, str):
        raise ContractValidationError(
            f"Field '{field_name}' must be a decimal integer string, got {type(value).__name__}."
        )
    if not _PAISE_RE.match(value):
        raise ContractValidationError(
            f"Field '{field_name}' contains malformed minor-unit value: {value!r}."
        )
    parsed = int(value)
    if not allow_negative and parsed < 0:
        raise ContractValidationError(
            f"Field '{field_name}' must be nonnegative, got {parsed}."
        )
    return parsed


def rupees_to_paise_str(value: Any) -> str:
    """Convert an exact decimal rupee string/value into an integer paise string."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ContractValidationError("Rupee amounts must be decimal strings, not float or bool.")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ContractValidationError(f"Invalid decimal rupee value: {value!r}") from exc
    if not dec.is_finite():
        raise ContractValidationError(f"Non-finite rupee value: {value!r}")
    return str(int((dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _parse_iso_date(val: Any, label: str) -> date:
    if not isinstance(val, str) or not _ISO_DATE_RE.match(val):
        raise ContractValidationError(f"{label} must be an ISO calendar date (YYYY-MM-DD).", code="invalid_request")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise ContractValidationError(f"Invalid calendar date for {label}: {val!r}", code="invalid_request") from exc


def _parse_utc_timestamp_ms(val: Any, label: str) -> int:
    if not isinstance(val, str) or not val.endswith("Z"):
        raise ContractValidationError(f"{label} must be a UTC ISO timestamp ending in 'Z'.")
    try:
        dt = datetime.fromisoformat(val[:-1] + "+00:00").astimezone(timezone.utc)
    except ValueError as exc:
        raise ContractValidationError(f"Invalid UTC timestamp for {label}: {val!r}") from exc
    return int(dt.timestamp() * 1000)


def build_financial_read_request(
    kind: str,
    limit: int,
    *,
    period: Optional[Dict[str, str]] = None,
    cursor: Optional[Dict[str, Any]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build and strictly validate a POST /api/ai/v2/financial-read request body."""
    if extra_fields:
        raise ContractValidationError(
            f"Unknown request field(s) rejected: {', '.join(sorted(extra_fields))}",
            code="invalid_request",
        )
    if kind not in EXTERNAL_KIND_FIELDS:
        raise ContractValidationError(f"Unsupported ExternalKind: {kind!r}", code="invalid_request")
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= MAX_PAGE_LIMIT):
        raise ContractValidationError(
            f"limit must be an integer between 1 and {MAX_PAGE_LIMIT}.",
            code="invalid_request",
        )

    if kind in PERIOD_REQUIRED_KINDS:
        if not isinstance(period, dict) or set(period.keys()) != {"from", "to"}:
            raise ContractValidationError(
                f"period {{from, to}} is required for '{kind}'.",
                code="invalid_request",
            )
        d_from = _parse_iso_date(period["from"], "period.from")
        d_to = _parse_iso_date(period["to"], "period.to")
        if d_from > d_to:
            raise ContractValidationError("period.from must not be after period.to.", code="invalid_request")
    elif period is not None:
        raise ContractValidationError(
            f"period is forbidden for external kind '{kind}'.",
            code="invalid_request",
        )

    if cursor is not None:
        if not isinstance(cursor, dict) or set(cursor.keys()) != {"snapshotId", "offset"}:
            raise ContractValidationError(
                "cursor must contain exact keys {snapshotId, offset}.",
                code="invalid_request",
            )
        if not isinstance(cursor["snapshotId"], str) or not cursor["snapshotId"]:
            raise ContractValidationError("cursor.snapshotId must be a nonempty string.", code="invalid_request")
        offset = cursor["offset"]
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ContractValidationError("cursor.offset must be a nonnegative integer.", code="invalid_request")

    body: Dict[str, Any] = {"version": "v2", "kind": kind, "limit": limit}
    if period is not None:
        body["period"] = {"from": period["from"], "to": period["to"]}
    if cursor is not None:
        body["cursor"] = {"snapshotId": cursor["snapshotId"], "offset": cursor["offset"]}
    return body


def validate_financial_read_response(
    payload: Any,
    *,
    expected_requested_kind: Optional[str] = None,
    expected_business_id: Optional[str] = None,
    expected_snapshot_id: Optional[str] = None,
    now_ms: Optional[int] = None,
    max_age_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Validate a Batch 4E V2 financial-read response body strictly."""
    if not isinstance(payload, dict) or payload.get("version") != "v2":
        raise ContractValidationError("Response must be a dict with version='v2'.")

    if payload.get("ok") is False:
        err = payload.get("error")
        if not isinstance(err, dict) or err.get("code") not in ALLOWED_READ_ERROR_CODES:
            raise ContractValidationError("Invalid v2 error envelope.")
        if not isinstance(err.get("retryable"), bool):
            raise ContractValidationError("Error envelope must include boolean retryable.")
        return payload

    state = payload.get("state")
    if state == "unavailable":
        if payload.get("reason") not in ("source_unavailable", "invalid_source"):
            raise ContractValidationError("Unavailable response must specify valid reason.")
        return payload

    if state not in ("ready", "stale"):
        raise ContractValidationError(f"Unsupported response state: {state!r}")

    req_kind = payload.get("requestedKind")
    if req_kind not in EXTERNAL_KIND_FIELDS:
        raise ContractValidationError(f"Invalid requestedKind: {req_kind!r}")
    if expected_requested_kind and req_kind != expected_requested_kind:
        raise ContractValidationError(f"requestedKind mismatch: expected {expected_requested_kind}, got {req_kind}.")

    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        raise ContractValidationError("Missing metadata object.")
    exp_canonical = canonical_kind(req_kind)
    if meta.get("kind") != exp_canonical:
        raise ContractValidationError(f"metadata.kind must be canonical '{exp_canonical}', got {meta.get('kind')!r}.")
    if meta.get("currency") != "INR":
        raise ContractValidationError(f"metadata.currency must be 'INR', got {meta.get('currency')!r}.")
    if meta.get("immutable") is not True:
        raise ContractValidationError("metadata.immutable must be true for v2 snapshots.")
    if meta.get("coverage") not in ("complete", "bounded"):
        raise ContractValidationError("metadata.coverage must be 'complete' or 'bounded'.")
    if meta.get("sourceRef") == "source_unverified" and payload.get("completeResult") is True:
        raise ContractValidationError("Unverified legacy sources must not certify completeResult=true.")

    snap_id = meta.get("snapshotId")
    if not isinstance(snap_id, str) or not snap_id:
        raise ContractValidationError("metadata.snapshotId must be a nonempty string.")
    if expected_snapshot_id and snap_id != expected_snapshot_id:
        raise ContractValidationError("Snapshot identity changed across pages.", code="stale_cursor")
    if expected_business_id and meta.get("businessId") != expected_business_id:
        raise ContractValidationError("metadata.businessId does not match expected business.")

    as_of_ms = _parse_utc_timestamp_ms(meta.get("asOf"), "metadata.asOf")
    _parse_utc_timestamp_ms(meta.get("observedAt"), "metadata.observedAt")

    src_count = meta.get("sourceCount")
    if src_count is not None:
        if isinstance(src_count, bool) or not isinstance(src_count, int) or src_count < 0:
            raise ContractValidationError("metadata.sourceCount must be nonnegative int or null.")
        if src_count > MAX_SOURCE_ROWS:
            raise ContractValidationError(f"sourceCount exceeds max {MAX_SOURCE_ROWS} rows.")

    rows = payload.get("rows")
    next_cursor = payload.get("nextCursor")
    complete_result = payload.get("completeResult")
    if not isinstance(rows, list) or not isinstance(complete_result, bool):
        raise ContractValidationError("rows must be a list and completeResult must be a boolean.")

    if state == "stale":
        if rows != [] or next_cursor is not None or complete_result is not False:
            raise ContractValidationError("Stale response must have rows=[], nextCursor=null, completeResult=false.")
        return payload

    # Check freshness against host clock if provided
    if now_ms is not None and max_age_ms is not None and (now_ms - as_of_ms) > max_age_ms:
        raise ContractValidationError("Snapshot exceeds configured max_age_ms.", code="stale_cursor")

    # Validate row fields, exact paise strings, ordering, and uniqueness
    expected_fields = ("id",) + EXTERNAL_KIND_FIELDS[exp_canonical]
    signed_fields = SIGNED_PAISE_FIELDS.get(exp_canonical, set())
    has_null_amount = False
    prev_id: Optional[str] = None

    for row in rows:
        if not isinstance(row, dict):
            raise ContractValidationError("Each row must be a JSON object.")
        if set(row.keys()) != set(expected_fields):
            raise ContractValidationError(
                f"Row fields mismatch for '{exp_canonical}': expected {expected_fields}, got {tuple(row.keys())}."
            )
        rid = row["id"]
        if not isinstance(rid, str) or not rid:
            raise ContractValidationError("Row id must be a nonempty string.")
        if prev_id is not None and rid <= prev_id:
            raise ContractValidationError("Rows must be strictly ordered by unique id.")
        prev_id = rid

        for key, val in row.items():
            if val is not None and not isinstance(val, str):
                raise ContractValidationError(f"Row field '{key}' must be string or null.")
            if key.endswith("Paise"):
                parsed = parse_paise_str(
                    val,
                    allow_negative=(key in signed_fields),
                    allow_null=True,
                    field_name=key,
                )
                if parsed is None:
                    has_null_amount = True
        if exp_canonical == "bank_transactions" and row.get("currency") != "INR":
            raise ContractValidationError("bank_transactions.currency must be 'INR'.")

    if next_cursor is not None:
        if not isinstance(next_cursor, dict) or set(next_cursor.keys()) != {"snapshotId", "offset"}:
            raise ContractValidationError("nextCursor must have exact keys {snapshotId, offset}.")
        if next_cursor["snapshotId"] != snap_id:
            raise ContractValidationError("nextCursor.snapshotId must match metadata.snapshotId.", code="stale_cursor")
        if complete_result:
            raise ContractValidationError("completeResult must be false when nextCursor is present.")

    if meta["coverage"] == "bounded" and complete_result:
        raise ContractValidationError("completeResult must be false when metadata.coverage is 'bounded'.")
    if has_null_amount and complete_result:
        raise ContractValidationError("completeResult must be false when any monetary amount is null.")

    return payload


def build_project_estimate_payload(estimate_input: Dict[str, Any]) -> Dict[str, str]:
    """Deterministic Batch 4E project_estimate calculation using exact integer paise."""
    required = {
        "materials", "labour", "equipment", "subcontractors",
        "overheads", "revenue", "contingencyPercent", "overrunPercent",
    }
    if set(estimate_input.keys()) != required:
        raise ContractValidationError(
            f"project_estimate requires exact fields: {sorted(required)}",
            code="invalid_request",
        )
    base_paise = sum(
        int(rupees_to_paise_str(estimate_input[k]))
        for k in ("materials", "labour", "equipment", "subcontractors", "overheads")
    )
    contingency_pct = Decimal(str(estimate_input["contingencyPercent"]))
    contingency_paise = int(
        (Decimal(base_paise) * contingency_pct / Decimal("100"))
        .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    total_cost = base_paise + contingency_paise
    revenue_paise = int(rupees_to_paise_str(estimate_input["revenue"]))
    profit = revenue_paise - total_cost
    return {"totalCost": str(total_cost), "profit": str(profit)}


def _validate_structured_action(action: Any) -> str:
    if not isinstance(action, dict):
        raise ContractValidationError("action must be a JSON object.", code="invalid_request")
    kind = action.get("kind")
    if kind == "voice_derived":
        if not isinstance(action.get("transcript"), str) or not action["transcript"].strip():
            raise ContractValidationError("voice_derived requires nonempty transcript.", code="invalid_request")
        inner = action.get("action")
        if not isinstance(inner, dict) or inner.get("kind") not in ALLOWED_STRUCTURED_ACTION_KINDS:
            raise ContractValidationError("voice_derived.action must be a valid StructuredAction.", code="invalid_request")
        _validate_structured_action(inner)
        return "voice_derived"

    if kind not in ALLOWED_STRUCTURED_ACTION_KINDS:
        raise ContractValidationError(f"Unsupported draft action kind: {kind!r}", code="invalid_request")

    if kind == "project_estimate":
        build_project_estimate_payload(action.get("input") or {})
    elif kind == "communication":
        inp = action.get("input")
        if not isinstance(inp, dict) or inp.get("kind") not in ALLOWED_COMMUNICATION_KINDS:
            raise ContractValidationError("Unsupported communication kind.", code="invalid_request")
    elif kind in ("sales_invoice", "purchase_bill"):
        if action.get("taxMode") not in ALLOWED_TAX_MODES:
            raise ContractValidationError("taxMode must be 'none', 'intra', or 'inter'.", code="invalid_request")
        lines = action.get("lines")
        if not isinstance(lines, list) or not lines:
            raise ContractValidationError(f"{kind} requires at least one line.", code="invalid_request")
        for line in lines:
            parse_paise_str(line.get("ratePaise"), allow_negative=False, allow_null=False, field_name="ratePaise")
            parse_paise_str(line.get("discountPaise"), allow_negative=False, allow_null=False, field_name="discountPaise")
    elif kind == "journal":
        lines = action.get("lines")
        if not isinstance(lines, list) or len(lines) < 2:
            raise ContractValidationError("journal requires at least 2 lines.", code="invalid_request")
        debit_total = 0
        credit_total = 0
        for line in lines:
            d = parse_paise_str(line.get("debitPaise"), allow_negative=False, allow_null=False, field_name="debitPaise")
            c = parse_paise_str(line.get("creditPaise"), allow_negative=False, allow_null=False, field_name="creditPaise")
            debit_total += d or 0
            credit_total += c or 0
        if debit_total != credit_total:
            raise ContractValidationError(
                f"journal lines must balance in integer paise (debit={debit_total}, credit={credit_total}).",
                code="invalid_request",
            )
    elif kind == "expenditure":
        inp = action.get("input")
        if not isinstance(inp, dict) or "amountRupees" not in inp:
            raise ContractValidationError("expenditure requires input.amountRupees.", code="invalid_request")
        rupees_to_paise_str(inp["amountRupees"])
    elif kind == "document_extraction":
        if not isinstance(action.get("text"), str):
            raise ContractValidationError("document_extraction requires string text.", code="invalid_request")
    elif kind == "quotation":
        if not isinstance(action.get("estimate"), dict):
            raise ContractValidationError("quotation requires estimate object.", code="invalid_request")
        build_project_estimate_payload(action["estimate"])
        if action.get("targetMarginBasisPoints") is not None:
            parse_paise_str(
                action["targetMarginBasisPoints"],
                allow_negative=False,
                allow_null=False,
                field_name="targetMarginBasisPoints",
            )
    return kind


def validate_draft_request(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("version") != "v1":
        raise ContractValidationError("DraftRequest must be a dict with version='v1'.", code="invalid_request")
    allowed_top = {"version", "action", "reviewFlags", "requestId"}
    extra = set(payload.keys()) - allowed_top
    if extra:
        raise ContractValidationError(f"Unknown DraftRequest fields: {sorted(extra)}", code="invalid_request")
    _validate_structured_action(payload.get("action"))
    flags = payload.get("reviewFlags") or []
    if not isinstance(flags, list) or any(f not in ALLOWED_REVIEW_FLAGS for f in flags):
        raise ContractValidationError("Invalid reviewFlags.", code="invalid_request")
    req_id = payload.get("requestId")
    if req_id is not None and (not isinstance(req_id, str) or not req_id.strip()):
        raise ContractValidationError("requestId must be a nonempty string when provided.", code="invalid_request")
    return payload


def validate_draft_response(payload: Any, *, require_strict_envelope: bool = True) -> Dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("version") != "v1":
        raise ContractValidationError("DraftResponse must have version='v1'.")
    if payload.get("ok") is False:
        err = payload.get("error")
        if not isinstance(err, dict) or err.get("code") not in ALLOWED_DRAFT_ERROR_CODES:
            raise ContractValidationError("Invalid DraftResponse error envelope.")
        return payload
    if payload.get("ok") is not True:
        raise ContractValidationError("DraftResponse must specify boolean ok.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ContractValidationError("DraftResponse missing data object.")
    if data.get("status") != "draft" or data.get("reviewRequired") is not True:
        raise ContractValidationError("DraftResponse must have status='draft' and reviewRequired=true.")
    if data.get("persistence") not in ("transient", "stored"):
        raise ContractValidationError("DraftResponse.data.persistence must be 'transient' or 'stored'.")
    if data["persistence"] == "stored" and not data.get("draftId"):
        raise ContractValidationError("Stored draft must include draftId.")
    if require_strict_envelope:
        if data.get("actionKind") not in ALLOWED_DRAFT_KINDS:
            raise ContractValidationError("DraftResponse.data.actionKind missing or invalid.")
        flags = data.get("reviewFlags")
        if not isinstance(flags, list) or "verify_source" not in flags:
            raise ContractValidationError("DraftResponse.data.reviewFlags must include 'verify_source'.")
    return payload


def ensure_authoritative_consent_available(consent_checker: Optional[Callable[[], bool]] = None) -> None:
    """Fail closed when the main application's authoritative consent service is unavailable."""
    if consent_checker is None:
        raise AuthoritativeConsentUnavailableError(
            "Main Vouch authoritative consent interface is unavailable; failing closed."
        )
    if not consent_checker():
        raise AuthoritativeConsentUnavailableError(
            "Authoritative consent denied or revoked; failing closed."
        )


class Batch4EFinancialClient:
    """Transport-independent client for POST /api/ai/v2/financial-read (no auto-retries)."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        client_factory: Optional[Callable[[], Any]] = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        consent_checker: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("VOUCH_API_BASE_URL", "")).strip().rstrip("/")
        self._client_factory = client_factory
        self.timeout_seconds = timeout_seconds
        self._consent_checker = consent_checker

    def read_page(
        self,
        kind: str,
        limit: int,
        *,
        period: Optional[Dict[str, str]] = None,
        cursor: Optional[Dict[str, Any]] = None,
        expected_business_id: Optional[str] = None,
        now_ms: Optional[int] = None,
        max_age_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        ensure_authoritative_consent_available(self._consent_checker)
        body = build_financial_read_request(kind, limit, period=period, cursor=cursor)
        if not self.base_url:
            raise ContractValidationError("VOUCH_API_BASE_URL is not configured.", code="unavailable")

        factory = self._client_factory or (lambda: httpx.Client(timeout=self.timeout_seconds))
        with factory() as client:
            resp = client.post(f"{self.base_url}{FINANCIAL_READ_PATH}", json=body)
            payload = resp.json()

        return validate_financial_read_response(
            payload,
            expected_requested_kind=kind,
            expected_business_id=expected_business_id,
            expected_snapshot_id=cursor["snapshotId"] if cursor else None,
            now_ms=now_ms,
            max_age_ms=max_age_ms,
        )

    def fetch_all_pages(
        self,
        kind: str,
        limit: int = MAX_PAGE_LIMIT,
        *,
        period: Optional[Dict[str, str]] = None,
        expected_business_id: Optional[str] = None,
        now_ms: Optional[int] = None,
        max_age_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Fetch all pages of one immutable snapshot, guarding against drift and duplicates."""
        cursor: Optional[Dict[str, Any]] = None
        snapshot_id: Optional[str] = None
        seen_ids: set[str] = set()
        seen_offsets: set[int] = set()
        all_rows: List[Dict[str, Any]] = []
        last_meta: Optional[Dict[str, Any]] = None

        while True:
            page = self.read_page(
                kind,
                limit,
                period=period,
                cursor=cursor,
                expected_business_id=expected_business_id,
                now_ms=now_ms,
                max_age_ms=max_age_ms,
            )
            if page.get("ok") is False or page.get("state") != "ready":
                return page

            meta = page["metadata"]
            last_meta = meta
            if snapshot_id is None:
                snapshot_id = meta["snapshotId"]
            elif meta["snapshotId"] != snapshot_id:
                raise ContractValidationError("Snapshot identity changed mid-pagination.", code="stale_cursor")

            for row in page["rows"]:
                if row["id"] in seen_ids:
                    raise ContractValidationError(f"Duplicate row id '{row['id']}' across pages.")
                seen_ids.add(row["id"])
                all_rows.append(row)

            nxt = page["nextCursor"]
            if nxt is None:
                break
            if nxt["offset"] in seen_offsets:
                raise ContractValidationError("Cursor offset repeated; aborting pagination.")
            seen_offsets.add(nxt["offset"])
            cursor = nxt

        if last_meta and last_meta.get("sourceCount") is not None and len(all_rows) != last_meta["sourceCount"]:
            raise ContractValidationError(
                f"Page aggregation mismatch: expected {last_meta['sourceCount']} rows, got {len(all_rows)}."
            )
        return {
            "version": "v2",
            "state": "ready",
            "requestedKind": kind,
            "metadata": last_meta,
            "rows": all_rows,
            "authoritativeComplete": bool(
                last_meta
                and last_meta["coverage"] == "complete"
                and last_meta.get("sourceRef") != "source_unverified"
                and (last_meta.get("sourceCount") is None or len(all_rows) == last_meta["sourceCount"])
            ),
        }


class Batch4EDraftClient:
    """Transport-independent client for POST /api/ai/v1/drafts/prepare."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        client_factory: Optional[Callable[[], Any]] = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        consent_checker: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.base_url = (base_url if base_url is not None else os.getenv("VOUCH_API_BASE_URL", "")).strip().rstrip("/")
        self._client_factory = client_factory
        self.timeout_seconds = timeout_seconds
        self._consent_checker = consent_checker

    def prepare(self, request_body: Dict[str, Any]) -> Dict[str, Any]:
        ensure_authoritative_consent_available(self._consent_checker)
        validate_draft_request(request_body)
        if not self.base_url:
            raise ContractValidationError("VOUCH_API_BASE_URL is not configured.", code="unavailable")

        factory = self._client_factory or (lambda: httpx.Client(timeout=self.timeout_seconds))
        with factory() as client:
            resp = client.post(f"{self.base_url}{DRAFTS_PREPARE_PATH}", json=request_body)
            payload = resp.json()

        return validate_draft_response(payload)
