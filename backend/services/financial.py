"""Financial formatting and trust helpers.

Currency symbols and data-quality notes are derived from dataset metadata and
verified Pandas results. No number originates from an LLM here.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

# Vouch is an Indian business finance product, so INR is the default. A
# different currency is only used when the data explicitly declares it.
_DEFAULT_CURRENCY = "₹"
_TOKEN_MAP = {
    "₹": "INR", "INR": "INR", "RS": "INR", "RUPEE": "INR", "RUPEES": "INR",
    "$": "USD", "USD": "USD", "DOLLAR": "USD", "DOLLARS": "USD",
    "€": "EUR", "EUR": "EUR", "£": "GBP", "GBP": "GBP",
}
_SYMBOL = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def currency_info(dataset: Dict[str, Any]) -> Dict[str, Any]:
    """Detect declared currencies from the dataset name and column names."""
    columns = dataset.get("columns_json") or []
    parts = [str(dataset.get("name") or "")]
    for column in columns:
        parts.append(str(column.get("name") or ""))
        parts.extend(str(sample) for sample in (column.get("samples") or [])[:5])
    blob = " ".join(parts).upper()

    detected = []
    for token, code in _TOKEN_MAP.items():
        if re.search(rf"(?<![A-Z]){re.escape(token)}(?![A-Z])", blob) and code not in detected:
            detected.append(code)

    if len(detected) == 1 and detected[0] != "INR":
        symbol = _SYMBOL[detected[0]]
    else:
        # INR default also covers the common case of no explicit marker.
        symbol = _DEFAULT_CURRENCY
    return {
        "symbol": symbol,
        "code": detected[0] if len(detected) == 1 else "INR",
        "mixed": len(detected) > 1,
        "detected": detected,
    }


def format_money(value: Any, currency: Optional[Dict[str, Any]] = None) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "not available"
    symbol = (currency or {}).get("symbol", _DEFAULT_CURRENCY)
    return f"{symbol}{number:,.2f}"


def format_percent(value: Any) -> str:
    try:
        return f"{float(value):.2f}%"
    except (TypeError, ValueError):
        return "not available"


def missing_value_note(result: Dict[str, Any]) -> Optional[str]:
    """Explain excluded missing values so they are never read as zero."""
    excluded = result.get("excluded_missing")
    column = result.get("column") or result.get("value_column")
    if not excluded:
        return None
    if column:
        return (
            f"{int(excluded):,} records with missing values in '{column}' were "
            "excluded from this calculation; they were not treated as zero."
        )
    return f"{int(excluded):,} missing values were excluded rather than treated as zero."


def invalid_date_note(result: Dict[str, Any]) -> Optional[str]:
    excluded = result.get("excluded_dates")
    if not excluded:
        return None
    return (
        f"{int(excluded):,} records had dates that could not be parsed and were "
        "excluded from the period analysis."
    )
