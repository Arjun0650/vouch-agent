"""Authoritative Vouch application data-source adapter (contract v1.1).

NOTE (AI-17): For the canonical Batch 4E wire specification
(POST /api/ai/v2/financial-read and POST /api/ai/v1/drafts/prepare), see
``backend/data/batch4e_contract.py``. This legacy adapter is preserved for
backward compatibility with AI-13/AI-14/AI-15 tests.

Connects to the main Vouch API only when VOUCH_API_BASE_URL is configured.
Supports snapshot freshness, pagination, incomplete coverage, unavailable data,
tenant context, and exact integer minor units / validated Decimal monetary values.

Never fabricates accounting records or presents partial data as complete totals.
Does not assume internal main-app TypeScript adapters are exposed as HTTP routes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

VOUCH_ENTITY_TYPES = {
    "projects",
    "customers",
    "suppliers",
    "vendors",
    "invoices",
    "sales_invoices",
    "purchase_bills",
    "expenses",
    "payments",
    "journals",
    "general_ledger",
    "trial_balance",
    "profit_and_loss",
    "balance_sheet",
    "cash_flow",
    "budgets",
    "milestones",
    "commitments",
    "quotations",
    "purchase_orders",
    "expenditure_requests",
    "bank_transactions",
}


class VouchIntegrationError(RuntimeError):
    """Raised when the authoritative Vouch data source is unconfigured, invalid, or fails."""


@dataclass(frozen=True)
class MoneyValue:
    """Exact monetary amount in integer minor units (e.g., paise for INR)."""

    minor_units: int
    currency: str = "INR"

    @classmethod
    def from_major(cls, amount: Any, currency: str = "INR") -> "MoneyValue":
        if isinstance(amount, bool):
            raise VouchIntegrationError("Invalid boolean monetary value.")
        try:
            dec = Decimal(str(amount))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise VouchIntegrationError(f"Invalid monetary value: {amount!r}") from exc
        if not dec.is_finite():
            raise VouchIntegrationError(f"Non-finite monetary value: {amount!r}")
        return cls(minor_units=int((dec * 100).to_integral_value()), currency=currency.upper())


@dataclass
class DataEnvelope:
    """Versioned snapshot envelope returned by authoritative Vouch read adapters."""

    entity_type: str
    business_id: str
    records: List[Dict[str, Any]] = field(default_factory=list)
    as_of: Optional[str] = None
    is_stale: bool = False
    is_complete: bool = True
    page: int = 1
    next_cursor: Optional[str] = None
    total_available: Optional[int] = None
    unavailable_reason: Optional[str] = None

    def to_dataframe(self) -> pd.DataFrame:
        return pd.DataFrame(self.records)


def safe_sum_minor_units(envelope: DataEnvelope, minor_field: str) -> Dict[str, Any]:
    """Sum exact integer minor units only from a fresh, complete, fully-valued envelope."""
    if envelope.unavailable_reason:
        return {
            "status": "unavailable",
            "reason": envelope.unavailable_reason,
            "is_complete": False,
            "total_minor": None,
        }
    if envelope.is_stale:
        return {
            "status": "stale",
            "reason": "Snapshot is stale; an authoritative total cannot be reported.",
            "is_complete": False,
            "total_minor": None,
            "as_of": envelope.as_of,
        }
    if (
        not envelope.is_complete
        or envelope.next_cursor is not None
        or (envelope.total_available is not None and envelope.total_available != len(envelope.records))
    ):
        return {
            "status": "incomplete",
            "reason": "Dataset is paginated or incomplete; partial sum cannot be reported as a full total.",
            "is_complete": False,
            "total_minor": None,
            "records_seen": len(envelope.records),
        }
    total = 0
    missing = 0
    for row in envelope.records:
        raw = row.get(minor_field)
        if raw is None:
            missing += 1
            continue
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise VouchIntegrationError(
                f"Expected integer minor units in '{minor_field}', got {type(raw).__name__}."
            )
        total += raw
    if missing:
        return {
            "status": "incomplete",
            "reason": "At least one record has no value for the requested monetary field.",
            "is_complete": False,
            "total_minor": None,
            "records_seen": len(envelope.records),
            "missing_values": missing,
            "as_of": envelope.as_of,
        }
    return {
        "status": "ok",
        "is_complete": True,
        "total_minor": total,
        "as_of": envelope.as_of,
        "is_stale": False,
    }

def parse_envelope(entity_type: str, business_id: str, payload: Any) -> DataEnvelope:
    """Parse either a v1.1 envelope dict or legacy raw JSON list safely."""
    if isinstance(payload, list):
        return DataEnvelope(
            entity_type=entity_type,
            business_id=business_id,
            records=payload,
            is_complete=True,
        )
    if not isinstance(payload, dict):
        raise VouchIntegrationError(f"Unexpected response format for {entity_type}.")

    records = payload.get("records")
    if records is None and payload.get("unavailable_reason"):
        records = []
    if not isinstance(records, list):
        raise VouchIntegrationError(f"Envelope for {entity_type} missing 'records' list.")

    return DataEnvelope(
        entity_type=entity_type,
        business_id=str(payload.get("business_id") or business_id),
        records=records,
        as_of=payload.get("as_of"),
        is_stale=bool(payload.get("is_stale", False)),
        is_complete=bool(payload.get("is_complete", payload.get("next_cursor") is None)),
        page=int(payload.get("page") or 1),
        next_cursor=payload.get("next_cursor"),
        total_available=payload.get("total_available"),
        unavailable_reason=payload.get("unavailable_reason"),
    )


class VouchAPISource:
    """Loads live tenant-scoped Vouch entities with explicit snapshot metadata."""

    def fetch_envelope(
        self,
        entity_type: str,
        business_id: str,
        auth_token: str = "",
        *,
        cursor: Optional[str] = None,
        limit: int = 100,
    ) -> DataEnvelope:
        if entity_type not in VOUCH_ENTITY_TYPES:
            raise VouchIntegrationError(f"Unsupported Vouch entity type: {entity_type}")

        base_url = os.getenv("VOUCH_API_BASE_URL", "").strip().rstrip("/")
        if not base_url:
            raise VouchIntegrationError(
                "VOUCH_API_BASE_URL is not configured. Live Vouch data integration is unavailable."
            )

        headers: Dict[str, str] = {"X-Business-Id": business_id}
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"

        params: Dict[str, Any] = {"limit": max(1, min(limit, 500))}
        if cursor:
            params["cursor"] = cursor

        url = f"{base_url}/api/v1/ai-data/{entity_type}"
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url, headers=headers, params=params)
            resp.raise_for_status()
            payload = resp.json()

        return parse_envelope(entity_type, business_id, payload)

    def load_entity(self, entity_type: str, business_id: str, auth_token: str = "") -> pd.DataFrame:
        envelope = self.fetch_envelope(entity_type, business_id, auth_token=auth_token)
        if envelope.unavailable_reason:
            raise VouchIntegrationError(
                f"Entity '{entity_type}' is unavailable: {envelope.unavailable_reason}"
            )
        return envelope.to_dataframe()
