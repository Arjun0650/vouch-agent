"""Authoritative Vouch application data-source adapter.

Connects to the main Vouch API when VOUCH_API_BASE_URL is configured.
Never fabricates accounting records when unconfigured or unreachable.
"""

from __future__ import annotations

import os
from typing import Any, Dict

import httpx
import pandas as pd


VOUCH_ENTITY_TYPES = {
    "sales_invoices",
    "purchase_bills",
    "vendors",
    "customers",
    "payments",
    "expenses",
    "bank_transactions",
    "journals",
    "general_ledger",
    "trial_balance",
    "profit_and_loss",
    "balance_sheet",
    "cash_flow",
}


class VouchIntegrationError(RuntimeError):
    """Raised when the authoritative Vouch data source is unconfigured or fails."""


class VouchAPISource:
    """Loads live tenant-scoped Vouch entities into a Pandas DataFrame."""

    def load_entity(self, entity_type: str, business_id: str, auth_token: str = "") -> pd.DataFrame:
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

        url = f"{base_url}/api/v1/ai-data/{entity_type}"
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            records = resp.json()

        if not isinstance(records, list):
            raise VouchIntegrationError(f"Unexpected response format for {entity_type}.")
        return pd.DataFrame(records)
