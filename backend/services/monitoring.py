"""Continuous monitoring, milestone checks, and alert generation."""

from __future__ import annotations

from typing import Any, Dict, List


def evaluate_alerts(business_id: str, metrics: Dict[str, Any]) -> List[Dict[str, str]]:
    """Evaluate business metrics and return structured, evidence-based alerts."""
    alerts: List[Dict[str, str]] = []

    overdue_bills = int(metrics.get("overdue_bills") or 0)
    if overdue_bills > 0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "payables",
            "message": f"{overdue_bills} overdue bill(s) require review.",
        })

    runway_days = metrics.get("cash_runway_days")
    if runway_days is not None and float(runway_days) < 30:
        alerts.append({
            "business_id": business_id,
            "severity": "high",
            "category": "cash_flow",
            "message": f"Estimated cash runway is {float(runway_days):.0f} days (below 30-day threshold).",
        })

    spend_change_pct = metrics.get("spend_change_pct")
    if spend_change_pct is not None and float(spend_change_pct) > 25.0:
        alerts.append({
            "business_id": business_id,
            "severity": "info",
            "category": "spending_spike",
            "message": f"Spending increased by {float(spend_change_pct):.1f}% compared to the prior period.",
        })

    overrun_pct = metrics.get("project_overrun_pct")
    if overrun_pct is not None and float(overrun_pct) > 10.0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "project_overrun",
            "message": f"Project cost overrun of {float(overrun_pct):.1f}% detected.",
        })

    return deduplicate_alerts(alerts)


def deduplicate_alerts(alerts: List[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    unique: List[Dict[str, str]] = []
    for alert in alerts:
        key = (alert.get("business_id"), alert.get("category"), alert.get("message"))
        if key not in seen:
            seen.add(key)
            unique.append(alert)
    return unique
