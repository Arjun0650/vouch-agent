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

import math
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

_PAISE_RE = re.compile(r"^\d+$")
_SIGNED_PAISE_RE = re.compile(r"^-?\d+$")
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
    if not isinstance(kind, str) or kind not in EXTERNAL_KIND_FIELDS:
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
    pattern = _SIGNED_PAISE_RE if allow_negative else _PAISE_RE
    if not pattern.fullmatch(value) or (allow_negative and value.startswith("-") and not value[1:].strip("0")):
        raise ContractValidationError(
            f"Field '{field_name}' contains malformed minor-unit value: {value!r}."
        )
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ContractValidationError(f"Field '{field_name}' is outside the supported integer range.") from exc
    if not allow_negative and parsed < 0:
        raise ContractValidationError(
            f"Field '{field_name}' must be nonnegative, got {parsed}."
        )
    return parsed


def rupees_to_paise_str(value: Any) -> str:
    """Convert an exact decimal rupee string/value into an integer paise string."""
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, str):
        raise ContractValidationError("Rupee amounts must be decimal strings, not float or bool.")
    if not re.fullmatch(r"\d+(?:\.\d{1,2})?", value):
        raise ContractValidationError("Rupee amounts must be nonnegative decimal strings with at most two places.")
    whole, dot, fraction = value.partition(".")
    minor = whole + (fraction.ljust(2, "0") if dot else "00")
    return minor.lstrip("0") or "0"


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
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 1:
            raise ContractValidationError("cursor.offset must be a positive integer.", code="invalid_request")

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
    expected_period: Optional[Dict[str, str]] = None,
    expected_cursor_offset: int = 0,
    now_ms: Optional[int] = None,
    max_age_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Validate a Batch 4E V2 financial-read response body strictly."""
    if not isinstance(payload, dict) or payload.get("version") != "v2":
        raise ContractValidationError("Response must be a dict with version='v2'.")

    if payload.get("ok") is False:
        if set(payload.keys()) != {"version", "ok", "error"}:
            raise ContractValidationError("V2 error envelope has unexpected fields.")
        err = payload.get("error")
        if (not isinstance(err, dict) or set(err.keys()) != {"code", "retryable"}
                or not isinstance(err.get("code"), str)
                or err.get("code") not in ALLOWED_READ_ERROR_CODES):
            raise ContractValidationError("Invalid v2 error envelope.")
        if not isinstance(err.get("retryable"), bool):
            raise ContractValidationError("Error envelope must include boolean retryable.")
        return payload

    state = payload.get("state")
    if state == "unavailable":
        if set(payload.keys()) != {"version", "state", "requestedKind", "reason"}:
            raise ContractValidationError("Unavailable response has unexpected fields.")
        req_kind = payload.get("requestedKind")
        if req_kind not in EXTERNAL_KIND_FIELDS:
            raise ContractValidationError("Unavailable response requestedKind is invalid.")
        if expected_requested_kind and req_kind != expected_requested_kind:
            raise ContractValidationError("Unavailable response requestedKind mismatch.")
        if payload.get("reason") not in ("source_unavailable", "invalid_source"):
            raise ContractValidationError("Unavailable response must specify valid reason.")
        return payload

    if state not in ("ready", "stale"):
        raise ContractValidationError(f"Unsupported response state: {state!r}")
    if set(payload.keys()) != {"version", "state", "requestedKind", "metadata", "rows", "nextCursor", "completeResult"}:
        raise ContractValidationError("Financial response has unexpected or missing fields.")

    req_kind = payload.get("requestedKind")
    if not isinstance(req_kind, str) or req_kind not in EXTERNAL_KIND_FIELDS:
        raise ContractValidationError(f"Invalid requestedKind: {req_kind!r}")
    if expected_requested_kind and req_kind != expected_requested_kind:
        raise ContractValidationError(f"requestedKind mismatch: expected {expected_requested_kind}, got {req_kind}.")

    meta = payload.get("metadata")
    if not isinstance(meta, dict):
        raise ContractValidationError("Missing metadata object.")
    meta_keys = {"snapshotId", "businessId", "kind", "asOf", "observedAt", "sourceRef",
                 "currency", "immutable", "coverage", "sourceCount"}
    if "period" in meta:
        meta_keys.add("period")
    if set(meta.keys()) != meta_keys:
        raise ContractValidationError("Snapshot metadata has unexpected or missing fields.")
    exp_canonical = canonical_kind(req_kind)
    if meta.get("kind") != exp_canonical:
        raise ContractValidationError(f"metadata.kind must be canonical '{exp_canonical}', got {meta.get('kind')!r}.")
    if meta.get("currency") != "INR":
        raise ContractValidationError(f"metadata.currency must be 'INR', got {meta.get('currency')!r}.")
    if meta.get("immutable") is not True:
        raise ContractValidationError("metadata.immutable must be true for v2 snapshots.")
    if meta.get("coverage") not in ("complete", "bounded"):
        raise ContractValidationError("metadata.coverage must be 'complete' or 'bounded'.")
    if meta.get("coverage") == "complete" and meta.get("sourceCount") is None:
        raise ContractValidationError("Complete coverage requires a known sourceCount.")
    if meta.get("sourceRef") == "source_unverified" and payload.get("completeResult") is True:
        raise ContractValidationError("Unverified legacy sources must not certify completeResult=true.")

    snap_id = meta.get("snapshotId")
    if not isinstance(snap_id, str) or not snap_id:
        raise ContractValidationError("metadata.snapshotId must be a nonempty string.")
    if expected_snapshot_id and snap_id != expected_snapshot_id:
        raise ContractValidationError("Snapshot identity changed across pages.", code="stale_cursor")
    if expected_business_id and meta.get("businessId") != expected_business_id:
        raise ContractValidationError("metadata.businessId does not match expected business.")
    if not isinstance(meta.get("businessId"), str) or not meta["businessId"]:
        raise ContractValidationError("metadata.businessId must be nonempty.")

    meta_period = meta.get("period")
    if req_kind in PERIOD_REQUIRED_KINDS:
        if not isinstance(meta_period, dict) or set(meta_period.keys()) != {"from", "to"}:
            raise ContractValidationError("Report snapshot metadata must include period {from, to}.")
        start, end = _parse_iso_date(meta_period["from"], "metadata.period.from"), _parse_iso_date(meta_period["to"], "metadata.period.to")
        if start > end:
            raise ContractValidationError("metadata.period.from must not be after metadata.period.to.")
        if expected_period is not None and meta_period != expected_period:
            raise ContractValidationError("Snapshot period does not match the requested period.")
    elif meta_period is not None:
        raise ContractValidationError("Non-report snapshot metadata must omit period.")
    elif expected_period is not None:
        raise ContractValidationError("Unexpected period for this resource.")

    as_of_ms = _parse_utc_timestamp_ms(meta.get("asOf"), "metadata.asOf")
    observed_ms = _parse_utc_timestamp_ms(meta.get("observedAt"), "metadata.observedAt")
    if as_of_ms > observed_ms:
        raise ContractValidationError("metadata.asOf cannot be later than observedAt.")
    if not isinstance(meta.get("sourceRef"), str) or not meta["sourceRef"].strip():
        raise ContractValidationError("metadata.sourceRef must be nonempty.")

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
    if len(rows) > MAX_PAGE_LIMIT:
        raise ContractValidationError(f"Response exceeds max page limit {MAX_PAGE_LIMIT}.")
    if src_count is not None and src_count < len(rows):
        raise ContractValidationError("metadata.sourceCount cannot be smaller than the page.")

    if state == "stale":
        if rows != [] or next_cursor is not None or complete_result is not False:
            raise ContractValidationError("Stale response must have rows=[], nextCursor=null, completeResult=false.")
        return payload

    # Check freshness against host clock if provided
    if now_ms is not None and max_age_ms is not None and (now_ms - as_of_ms) > max_age_ms:
        raise ContractValidationError("Snapshot exceeds configured max_age_ms.", code="stale_cursor")
    if now_ms is not None and (observed_ms > now_ms or as_of_ms > now_ms):
        raise ContractValidationError("Snapshot timestamps cannot be in the future.")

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
        offset = next_cursor["offset"]
        if (next_cursor["snapshotId"] != snap_id or isinstance(offset, bool)
                or not isinstance(offset, int) or offset <= 0):
            raise ContractValidationError("nextCursor identity or offset is invalid.", code="stale_cursor")
        if offset != expected_cursor_offset + len(rows):
            raise ContractValidationError("nextCursor.offset does not follow this page.", code="stale_cursor")
        if not rows:
            raise ContractValidationError("A page with nextCursor must contain rows.", code="stale_cursor")
        if next_cursor["snapshotId"] != snap_id:
            raise ContractValidationError("nextCursor.snapshotId must match metadata.snapshotId.", code="stale_cursor")
        if complete_result:
            raise ContractValidationError("completeResult must be false when nextCursor is present.")

    if meta["coverage"] == "bounded" and complete_result:
        raise ContractValidationError("completeResult must be false when metadata.coverage is 'bounded'.")
    if has_null_amount and complete_result:
        raise ContractValidationError("completeResult must be false when any monetary amount is null.")
    if complete_result and (
        meta["coverage"] != "complete" or src_count is None or src_count != len(rows)
        or expected_cursor_offset != 0 or now_ms is None or max_age_ms is None
    ):
        raise ContractValidationError("completeResult requires a fresh single-page complete snapshot.")

    if exp_canonical == "purchase_orders":
        if any(row.get("currency") != "INR" for row in rows):
            raise ContractValidationError("purchase_orders.currency must be 'INR'.")

    return payload


def build_project_estimate_payload(estimate_input: Dict[str, Any]) -> Dict[str, str]:
    """Deterministic Batch 4E project_estimate calculation using exact integer paise."""
    required = {
        "materials", "labour", "equipment", "subcontractors",
        "overheads", "revenue", "contingencyPercent", "overrunPercent",
    }
    if not isinstance(estimate_input, dict) or set(estimate_input.keys()) != required:
        raise ContractValidationError(
            f"project_estimate requires exact fields: {sorted(required)}",
            code="invalid_request",
        )
    base_paise = sum(
        int(rupees_to_paise_str(estimate_input[k]))
        for k in ("materials", "labour", "equipment", "subcontractors", "overheads")
    )
    contingency_pct = _decimal_string(estimate_input["contingencyPercent"], "contingencyPercent")
    _decimal_string(estimate_input["overrunPercent"], "overrunPercent")
    contingency_paise = int(
        (Decimal(base_paise) * contingency_pct / Decimal("100"))
        .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    total_cost = base_paise + contingency_paise
    revenue_paise = int(rupees_to_paise_str(estimate_input["revenue"]))
    profit = revenue_paise - total_cost
    return {"totalCost": str(total_cost), "profit": str(profit)}


def _require_exact_fields(value: Any, required: set[str], optional: set[str], label: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractValidationError(f"{label} must be a JSON object.", code="invalid_request")
    keys = set(value)
    if not required.issubset(keys) or keys - required - optional:
        raise ContractValidationError(
            f"{label} fields do not match the contract; missing={sorted(required - keys)}, "
            f"unknown={sorted(keys - required - optional)}.",
            code="invalid_request",
        )
    return value


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractValidationError(f"{label} must be a nonempty string.", code="invalid_request")
    return value


def _decimal_string(value: Any, label: str, *, allow_zero: bool = True) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"\d+(?:\.\d+)?", value):
        raise ContractValidationError(f"{label} must be a nonnegative decimal string.", code="invalid_request")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ContractValidationError(f"{label} must be a finite decimal string.", code="invalid_request") from exc
    if not result.is_finite() or (not allow_zero and result <= 0):
        raise ContractValidationError(f"{label} is outside the supported range.", code="invalid_request")
    return result


def _iso_date(value: Any, label: str) -> None:
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        raise ContractValidationError(f"{label} must be an ISO date.", code="invalid_request")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ContractValidationError(f"{label} must be a valid ISO date.", code="invalid_request") from exc


def _validate_document_line(line: Any, label: str) -> None:
    required = {"itemId", "description", "hsnSac", "quantity", "ratePaise", "discountPaise", "taxPercent"}
    line = _require_exact_fields(line, required, set(), label)
    if line["itemId"] is not None:
        _required_text(line["itemId"], f"{label}.itemId")
    if not isinstance(line["description"], str) or not isinstance(line["hsnSac"], str):
        raise ContractValidationError(f"{label} description and hsnSac must be strings.", code="invalid_request")
    _decimal_string(line["quantity"], f"{label}.quantity", allow_zero=False)
    parse_paise_str(line["ratePaise"], allow_negative=False, allow_null=False, field_name=f"{label}.ratePaise")
    parse_paise_str(line["discountPaise"], allow_negative=False, allow_null=False, field_name=f"{label}.discountPaise")
    _decimal_string(line["taxPercent"], f"{label}.taxPercent")


def _validate_json_value(value: Any, label: str = "payload") -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ContractValidationError(f"{label} contains a non-finite number.")
        return
    if isinstance(value, list):
        for index, child in enumerate(value):
            _validate_json_value(child, f"{label}[{index}]")
        return
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ContractValidationError(f"{label} object keys must be strings.")
        for key, child in value.items():
            _validate_json_value(child, f"{label}.{key}")
        return
    raise ContractValidationError(f"{label} contains a value outside JsonValue.")


def _validate_structured_action(action: Any) -> str:
    if not isinstance(action, dict):
        raise ContractValidationError("action must be a JSON object.", code="invalid_request")
    kind = action.get("kind")
    if kind == "voice_derived":
        action = _require_exact_fields(action, {"kind", "transcript", "action"}, set(), "voice_derived")
        _required_text(action["transcript"], "voice_derived.transcript")
        inner = action["action"]
        if not isinstance(inner, dict) or inner.get("kind") not in ALLOWED_STRUCTURED_ACTION_KINDS:
            raise ContractValidationError("voice_derived.action must be a valid StructuredAction.", code="invalid_request")
        _validate_structured_action(inner)
        return "voice_derived"

    if not isinstance(kind, str) or kind not in ALLOWED_STRUCTURED_ACTION_KINDS:
        raise ContractValidationError(f"Unsupported draft action kind: {kind!r}", code="invalid_request")

    if kind == "project_estimate":
        action = _require_exact_fields(action, {"kind", "input"}, set(), "project_estimate")
        build_project_estimate_payload(action["input"])
    elif kind == "quotation":
        action = _require_exact_fields(
            action,
            {"kind", "requestId", "customerId", "title", "estimate", "lines", "targetMarginBasisPoints"},
            set(),
            "quotation",
        )
        for field in ("requestId", "customerId", "title"):
            _required_text(action[field], f"quotation.{field}")
        build_project_estimate_payload(action["estimate"])
        if not isinstance(action["lines"], list) or not action["lines"]:
            raise ContractValidationError("quotation.lines must contain at least one line.", code="invalid_request")
        for index, line in enumerate(action["lines"]):
            line = _require_exact_fields(line, {"description", "quantity", "unitPaise"}, set(), f"quotation.lines[{index}]")
            if not isinstance(line["description"], str):
                raise ContractValidationError("quotation line description must be a string.", code="invalid_request")
            _decimal_string(line["quantity"], "quotation line quantity", allow_zero=False)
            parse_paise_str(line["unitPaise"], allow_negative=False, allow_null=False, field_name="unitPaise")
        margin = action["targetMarginBasisPoints"]
        if margin is not None:
            parse_paise_str(margin, allow_negative=False, allow_null=False, field_name="targetMarginBasisPoints")
    elif kind in ("sales_invoice", "purchase_bill"):
        required = {"kind", "counterpartyId", "date", "dueDate", "taxMode", "lines"}
        action = _require_exact_fields(action, required, set(), kind)
        _required_text(action["counterpartyId"], f"{kind}.counterpartyId")
        _iso_date(action["date"], f"{kind}.date")
        _iso_date(action["dueDate"], f"{kind}.dueDate")
        if not isinstance(action["taxMode"], str) or action["taxMode"] not in ALLOWED_TAX_MODES:
            raise ContractValidationError("taxMode must be 'none', 'intra', or 'inter'.", code="invalid_request")
        if not isinstance(action["lines"], list) or not action["lines"]:
            raise ContractValidationError(f"{kind} requires at least one line.", code="invalid_request")
        for index, line in enumerate(action["lines"]):
            _validate_document_line(line, f"{kind}.lines[{index}]")
    elif kind == "journal":
        action = _require_exact_fields(action, {"kind", "date", "memo", "lines"}, set(), "journal")
        _iso_date(action["date"], "journal.date")
        if not isinstance(action["memo"], str):
            raise ContractValidationError("journal.memo must be a string.", code="invalid_request")
        lines = action["lines"]
        if not isinstance(lines, list) or len(lines) < 2:
            raise ContractValidationError("journal requires at least 2 lines.", code="invalid_request")
        debit_total = 0
        credit_total = 0
        for index, raw_line in enumerate(lines):
            line = _require_exact_fields(
                raw_line, {"accountId", "debitPaise", "creditPaise"}, {"description"}, f"journal.lines[{index}]"
            )
            _required_text(line["accountId"], f"journal.lines[{index}].accountId")
            if "description" in line and not isinstance(line["description"], str):
                raise ContractValidationError("journal line description must be a string.", code="invalid_request")
            debit = parse_paise_str(line["debitPaise"], allow_negative=False, allow_null=False, field_name="debitPaise") or 0
            credit = parse_paise_str(line["creditPaise"], allow_negative=False, allow_null=False, field_name="creditPaise") or 0
            if bool(debit) == bool(credit):
                raise ContractValidationError("Each journal line must have exactly one positive side.", code="invalid_request")
            debit_total += debit
            credit_total += credit
        if debit_total != credit_total:
            raise ContractValidationError(
                f"journal lines must balance in integer paise (debit={debit_total}, credit={credit_total}).",
                code="invalid_request",
            )
    elif kind == "expenditure":
        action = _require_exact_fields(action, {"kind", "input"}, set(), "expenditure")
        inp = _require_exact_fields(
            action["input"], {"claimantName", "description", "amountRupees", "categoryAccountId", "date"},
            set(), "expenditure.input",
        )
        _required_text(inp["claimantName"], "expenditure.input.claimantName")
        if not isinstance(inp["description"], str):
            raise ContractValidationError("expenditure.input.description must be a string.", code="invalid_request")
        rupees_to_paise_str(inp["amountRupees"])
        _required_text(inp["categoryAccountId"], "expenditure.input.categoryAccountId")
        _iso_date(inp["date"], "expenditure.input.date")
    elif kind == "document_extraction":
        action = _require_exact_fields(action, {"kind", "text"}, set(), "document_extraction")
        if not isinstance(action["text"], str):
            raise ContractValidationError("document_extraction requires string text.", code="invalid_request")
    elif kind == "communication":
        action = _require_exact_fields(action, {"kind", "input"}, set(), "communication")
        inp = _require_exact_fields(
            action["input"], {"requestId", "kind", "audience", "subject", "body", "relatedIds"},
            set(), "communication.input",
        )
        if not isinstance(inp["kind"], str) or inp["kind"] not in ALLOWED_COMMUNICATION_KINDS:
            raise ContractValidationError("Unsupported communication kind.", code="invalid_request")
        for field in ("requestId", "audience", "subject", "body"):
            _required_text(inp[field], f"communication.input.{field}")
        if not isinstance(inp["relatedIds"], list) or any(not isinstance(item, str) or not item for item in inp["relatedIds"]):
            raise ContractValidationError("communication.input.relatedIds must be an array of nonempty strings.", code="invalid_request")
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
    if not isinstance(flags, list) or any(not isinstance(f, str) or f not in ALLOWED_REVIEW_FLAGS for f in flags):
        raise ContractValidationError("Invalid reviewFlags.", code="invalid_request")
    req_id = payload.get("requestId")
    if req_id is not None and (not isinstance(req_id, str) or not req_id.strip()):
        raise ContractValidationError("requestId must be a nonempty string when provided.", code="invalid_request")
    return payload


def validate_draft_response(
    payload: Any,
    *,
    require_strict_envelope: bool = True,
    expected_action_kind: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("version") != "v1":
        raise ContractValidationError("DraftResponse must have version='v1'.")
    if payload.get("ok") is False:
        if set(payload.keys()) != {"version", "ok", "error"}:
            raise ContractValidationError("DraftResponse error envelope has unexpected fields.")
        err = payload.get("error")
        if (
            not isinstance(err, dict)
            or set(err.keys()) != {"code", "retryable"}
            or not isinstance(err.get("code"), str)
            or err.get("code") not in ALLOWED_DRAFT_ERROR_CODES
            or not isinstance(err.get("retryable"), bool)
        ):
            raise ContractValidationError("Invalid DraftResponse error envelope.")
        return payload
    if payload.get("ok") is not True or set(payload.keys()) != {"version", "ok", "data"}:
        raise ContractValidationError("DraftResponse must be the exact success envelope.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ContractValidationError("DraftResponse missing data object.")
    allowed = {"status", "actionKind", "reviewRequired", "reviewFlags", "payload", "persistence", "draftId"}
    if set(data.keys()) - allowed:
        raise ContractValidationError("DraftResponse.data contains unexpected fields.")
    required = {"status", "actionKind", "reviewRequired", "reviewFlags", "payload", "persistence"}
    if not required.issubset(data):
        raise ContractValidationError("DraftResponse.data is missing required contract fields.")
    if data.get("status") != "draft" or data.get("reviewRequired") is not True:
        raise ContractValidationError("DraftResponse must have status='draft' and reviewRequired=true.")
    action_kind = data.get("actionKind")
    if not isinstance(action_kind, str) or action_kind not in ALLOWED_DRAFT_KINDS:
        raise ContractValidationError("DraftResponse.data.actionKind is missing or invalid.")
    if expected_action_kind is not None and action_kind != expected_action_kind:
        raise ContractValidationError("DraftResponse actionKind does not match the requested action.")
    flags = data.get("reviewFlags")
    if (
        not isinstance(flags, list)
        or "verify_source" not in flags
        or any(not isinstance(flag, str) or flag not in ALLOWED_REVIEW_FLAGS for flag in flags)
    ):
        raise ContractValidationError("DraftResponse.data.reviewFlags must include 'verify_source'.")
    if len(flags) != len(set(flags)):
        raise ContractValidationError("DraftResponse.data.reviewFlags must not contain duplicates.")
    _validate_json_value(data["payload"])
    persistence = data.get("persistence")
    if persistence not in ("transient", "stored"):
        raise ContractValidationError("DraftResponse.data.persistence must be 'transient' or 'stored'.")
    if persistence == "stored":
        _required_text(data.get("draftId"), "DraftResponse.data.draftId")
    elif "draftId" in data:
        raise ContractValidationError("Transient draft must not claim a draftId.")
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
            expected_period=period,
            expected_cursor_offset=cursor["offset"] if cursor else 0,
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
        """Fetch all pages of one immutable snapshot without promoting incomplete coverage."""
        cursor: Optional[Dict[str, Any]] = None
        snapshot_id: Optional[str] = None
        metadata_signature: Optional[Tuple[Any, ...]] = None
        seen_ids: set[str] = set()
        seen_offsets: set[int] = set()
        all_rows: List[Dict[str, Any]] = []
        last_meta: Optional[Dict[str, Any]] = None
        missing_money = False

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
                signature_keys = ("businessId", "kind", "period", "asOf", "observedAt",
                                  "sourceRef", "currency", "immutable", "coverage", "sourceCount")
                metadata_signature = tuple(meta.get(key) for key in signature_keys)
            elif meta["snapshotId"] != snapshot_id:
                raise ContractValidationError("Snapshot identity changed mid-pagination.", code="stale_cursor")
            else:
                signature_keys = ("businessId", "kind", "period", "asOf", "observedAt",
                                  "sourceRef", "currency", "immutable", "coverage", "sourceCount")
                if tuple(meta.get(key) for key in signature_keys) != metadata_signature:
                    raise ContractValidationError("Snapshot metadata changed mid-pagination.", code="stale_cursor")

            for row in page["rows"]:
                if row["id"] in seen_ids:
                    raise ContractValidationError(f"Duplicate row id '{row['id']}' across pages.")
                seen_ids.add(row["id"])
                missing_money = missing_money or any(
                    key.endswith("Paise") and value is None for key, value in row.items()
                )
                all_rows.append(row)

            nxt = page["nextCursor"]
            if nxt is None:
                break
            if nxt["offset"] in seen_offsets:
                raise ContractValidationError("Cursor offset repeated; aborting pagination.", code="stale_cursor")
            seen_offsets.add(nxt["offset"])
            cursor = nxt

        source_count = last_meta.get("sourceCount") if last_meta else None
        if source_count is not None and len(all_rows) != source_count:
            raise ContractValidationError(
                f"Page aggregation mismatch: expected {source_count} rows, got {len(all_rows)}.",
                code="stale_cursor",
            )
        return {
            "version": "v2",
            "state": "ready",
            "requestedKind": kind,
            "metadata": last_meta,
            "rows": all_rows,
            "authoritativeComplete": bool(
                last_meta
                and expected_business_id
                and now_ms is not None
                and max_age_ms is not None
                and last_meta["coverage"] == "complete"
                and last_meta.get("sourceRef") != "source_unverified"
                and source_count is not None
                and len(all_rows) == source_count
                and not missing_money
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

        return validate_draft_response(payload, expected_action_kind=request_body["action"]["kind"])
