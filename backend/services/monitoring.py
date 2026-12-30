"""Continuous monitoring, milestone checks, and durable alert management.

Covers overdue customer receivables, overdue supplier payables, cash-flow
risks, project cost overruns, budget deviations, spending anomalies, upcoming
milestones, and expected vs actual project profitability.
No external notifications are sent; no live scheduler is activated.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import db


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _dedup_key(category: str, entity_ref: str, message: str) -> str:
    raw = f"{category}|{entity_ref}|{message}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def evaluate_alerts(business_id: str, metrics: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Evaluate business metrics and return structured, evidence-based alerts."""
    alerts: List[Dict[str, Any]] = []

    overdue_bills = int(metrics.get("overdue_bills") or 0)
    if overdue_bills > 0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "payables",
            "entity_ref": str(metrics.get("entity_ref") or ""),
            "message": f"{overdue_bills} overdue bill(s) require review.",
        })

    overdue_receivables = int(metrics.get("overdue_receivables") or 0)
    if overdue_receivables > 0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "receivables",
            "entity_ref": str(metrics.get("entity_ref") or ""),
            "message": f"{overdue_receivables} overdue customer invoice(s) require follow-up.",
        })

    runway_days = metrics.get("cash_runway_days")
    if runway_days is not None and float(runway_days) < 30:
        alerts.append({
            "business_id": business_id,
            "severity": "high",
            "category": "cash_flow",
            "entity_ref": str(metrics.get("entity_ref") or ""),
            "message": f"Estimated cash runway is {float(runway_days):.0f} days (below 30-day threshold).",
        })

    spend_change_pct = metrics.get("spend_change_pct")
    if spend_change_pct is not None and float(spend_change_pct) > 25.0:
        alerts.append({
            "business_id": business_id,
            "severity": "info",
            "category": "spending_spike",
            "entity_ref": str(metrics.get("entity_ref") or ""),
            "message": f"Spending increased by {float(spend_change_pct):.1f}% compared to the prior period.",
        })

    overrun_pct = metrics.get("project_overrun_pct")
    if overrun_pct is not None and float(overrun_pct) > 10.0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "project_overrun",
            "entity_ref": str(metrics.get("project_name") or metrics.get("entity_ref") or ""),
            "message": f"Project cost overrun of {float(overrun_pct):.1f}% detected.",
        })

    budget_dev_pct = metrics.get("budget_deviation_pct")
    if budget_dev_pct is not None and abs(float(budget_dev_pct)) > 15.0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "budget_deviation",
            "entity_ref": str(metrics.get("budget_name") or metrics.get("entity_ref") or ""),
            "message": f"Budget deviation of {float(budget_dev_pct):.1f}% detected.",
        })

    upcoming_milestones = int(metrics.get("upcoming_milestones_due_7d") or 0)
    if upcoming_milestones > 0:
        alerts.append({
            "business_id": business_id,
            "severity": "info",
            "category": "milestone",
            "entity_ref": str(metrics.get("project_name") or metrics.get("entity_ref") or ""),
            "message": f"{upcoming_milestones} milestone payment(s) due within 7 days.",
        })

    profit_gap_pct = metrics.get("expected_vs_actual_margin_gap_pct")
    if profit_gap_pct is not None and float(profit_gap_pct) < -5.0:
        alerts.append({
            "business_id": business_id,
            "severity": "warning",
            "category": "project_profitability",
            "entity_ref": str(metrics.get("project_name") or metrics.get("entity_ref") or ""),
            "message": f"Actual project margin trails expected margin by {abs(float(profit_gap_pct)):.1f} percentage points.",
        })

    return deduplicate_alerts(alerts)


def deduplicate_alerts(alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    unique: List[Dict[str, Any]] = []
    for alert in alerts:
        key = (alert.get("business_id"), alert.get("category"), alert.get("entity_ref", ""), alert.get("message"))
        if key not in seen:
            seen.add(key)
            unique.append(alert)
    return unique


def record_alerts(business_id: str, alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Persist alerts with tenant-scoped deduplication (increments occurrences on repeat)."""
    now = _utc_now()
    stored: List[Dict[str, Any]] = []
    with db.get_connection() as conn:
        for alert in deduplicate_alerts(alerts):
            entity_ref = str(alert.get("entity_ref") or "")
            category = str(alert.get("category") or "general")
            message = str(alert.get("message") or "")
            severity = str(alert.get("severity") or "info")
            dedup_key = _dedup_key(category, entity_ref, message)

            existing = conn.execute(
                "SELECT id, occurrences, status FROM ai_alerts WHERE business_id = ? AND dedup_key = ?",
                (business_id, dedup_key),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO ai_alerts (
                        business_id, dedup_key, severity, category, entity_ref,
                        message, status, occurrences, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'open', 1, ?, ?)
                    """,
                    (business_id, dedup_key, severity, category, entity_ref, message, now, now),
                )
                row = conn.execute("SELECT * FROM ai_alerts WHERE id = ?", (cur.lastrowid,)).fetchone()
            else:
                conn.execute(
                    """
                    UPDATE ai_alerts
                    SET occurrences = occurrences + 1, last_seen_at = ?, severity = ?
                    WHERE id = ? AND business_id = ?
                    """,
                    (now, severity, existing["id"], business_id),
                )
                row = conn.execute("SELECT * FROM ai_alerts WHERE id = ?", (existing["id"],)).fetchone()
            stored.append(dict(row))
    return stored


def list_alerts(business_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM ai_alerts WHERE business_id = ? AND status = ? ORDER BY last_seen_at DESC",
                (business_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM ai_alerts WHERE business_id = ? ORDER BY last_seen_at DESC",
                (business_id,),
            ).fetchall()
    return [dict(r) for r in rows]


def acknowledge_alert(business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]:
    now = _utc_now()
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE ai_alerts
            SET status = 'acknowledged', acknowledged_by = ?, acknowledged_at = ?
            WHERE id = ? AND business_id = ? AND status = 'open'
            """,
            (actor, now, alert_id, business_id),
        )
        if cur.rowcount == 0:
            row = conn.execute(
                "SELECT * FROM ai_alerts WHERE id = ? AND business_id = ?",
                (alert_id, business_id),
            ).fetchone()
            return dict(row) if row else None
        row = conn.execute(
            "SELECT * FROM ai_alerts WHERE id = ? AND business_id = ?",
            (alert_id, business_id),
        ).fetchone()
    return dict(row) if row else None


def resolve_alert(business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]:
    now = _utc_now()
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE ai_alerts
            SET status = 'resolved', resolved_by = ?, resolved_at = ?
            WHERE id = ? AND business_id = ?
            """,
            (actor, now, alert_id, business_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM ai_alerts WHERE id = ? AND business_id = ?",
            (alert_id, business_id),
        ).fetchone()
    return dict(row) if row else None
