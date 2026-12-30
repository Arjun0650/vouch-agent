"""Durable, tenant-scoped business profiling, provenance, and revision history.

Backed by SQLite tables (ai_business_profiles, ai_profile_revisions,
ai_project_estimates) so state survives restarts. Unverified AI-suggested
values are never treated as confirmed business facts.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

import db
import hindsight_memory

DEFAULT_STALE_DAYS = 90
VALID_SECTIONS = {
    "preferences": "preferences_json",
    "facts": "facts_json",
    "cost_knowledge": "cost_knowledge_json",
    "customer_intel": "customer_intel_json",
}
VALID_SOURCES = {"user_confirmed", "system_verified", "ai_suggested"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _is_stale(last_confirmed_at: Optional[str], max_age_days: int = DEFAULT_STALE_DAYS) -> bool:
    parsed = _parse_iso(last_confirmed_at)
    if parsed is None:
        return True
    return (datetime.now(timezone.utc) - parsed) > timedelta(days=max_age_days)


def _load_json(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _to_minor_units(value: Any) -> int:
    """Convert numeric currency amount (major units) to exact integer minor units."""
    dec = Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return int(dec * 100)


def get_profile(business_id: str, stale_after_days: int = DEFAULT_STALE_DAYS) -> Dict[str, Any]:
    """Return durable tenant-scoped profile with provenance and staleness metadata."""
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM ai_business_profiles WHERE business_id = ?",
            (business_id,),
        ).fetchone()
    if row is None:
        return {
            "business_id": business_id,
            "preferences": {},
            "facts": {},
            "cost_knowledge": {},
            "customer_intel": {},
            "consent_revoked": False,
            "consent_updated_at": None,
            "last_confirmed_at": None,
            "updated_at": None,
            "is_stale": True,
        }
    return {
        "business_id": row["business_id"],
        "preferences": _load_json(row["preferences_json"]),
        "facts": _load_json(row["facts_json"]),
        "cost_knowledge": _load_json(row["cost_knowledge_json"]),
        "customer_intel": _load_json(row["customer_intel_json"]),
        "consent_revoked": bool(row["consent_revoked"]),
        "consent_updated_at": row["consent_updated_at"],
        "last_confirmed_at": row["last_confirmed_at"],
        "updated_at": row["updated_at"],
        "is_stale": _is_stale(row["last_confirmed_at"], stale_after_days),
    }


def update_profile(
    business_id: str,
    updates: Dict[str, Any],
    *,
    section: str = "preferences",
    source_type: str = "user_confirmed",
    confirmed: bool = True,
    updated_by: str = "user",
) -> Dict[str, Any]:
    """Persist updates to a profile section and record field-level revision history.

    Unconfirmed AI suggestions cannot overwrite confirmed business facts.
    """
    if section not in VALID_SECTIONS:
        raise ValueError(f"Unsupported profile section: {section}")
    if source_type not in VALID_SOURCES:
        raise ValueError(f"Unsupported source_type: {source_type}")
    if source_type == "ai_suggested" and confirmed:
        raise ValueError("AI-suggested values cannot be saved as confirmed without user verification.")

    col = VALID_SECTIONS[section]
    now = _utc_now()
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM ai_business_profiles WHERE business_id = ?",
            (business_id,),
        ).fetchone()
        if row is None:
            current_data: Dict[str, Any] = {}
            conn.execute(
                "INSERT INTO ai_business_profiles (business_id, last_confirmed_at, updated_at) VALUES (?, ?, ?)",
                (business_id, now if confirmed else None, now),
            )
            last_confirmed = now if confirmed else None
        else:
            current_data = _load_json(row[col])
            last_confirmed = now if confirmed else row["last_confirmed_at"]

        for key, new_val in updates.items():
            old_val = current_data.get(key)
            # Protect confirmed facts from being silently overwritten by unverified AI suggestions.
            if source_type == "ai_suggested" and not confirmed and key in current_data:
                conn.execute(
                    """
                    INSERT INTO ai_profile_revisions (
                        business_id, section, field_key, old_value_json, new_value_json,
                        source_type, confirmed, updated_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        business_id, section, str(key),
                        json.dumps(old_val), json.dumps(new_val),
                        source_type, updated_by, now,
                    ),
                )
                continue

            current_data[key] = new_val
            conn.execute(
                """
                INSERT INTO ai_profile_revisions (
                    business_id, section, field_key, old_value_json, new_value_json,
                    source_type, confirmed, updated_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    business_id, section, str(key),
                    json.dumps(old_val), json.dumps(new_val),
                    source_type, 1 if confirmed else 0, updated_by, now,
                ),
            )

        conn.execute(
            f"UPDATE ai_business_profiles SET {col} = ?, last_confirmed_at = ?, updated_at = ? WHERE business_id = ?",
            (json.dumps(current_data), last_confirmed, now, business_id),
        )
    return get_profile(business_id)


def get_revisions(business_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, business_id, section, field_key, old_value_json, new_value_json,
                   source_type, confirmed, updated_by, created_at
            FROM ai_profile_revisions
            WHERE business_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (business_id, max(1, min(limit, 200))),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "business_id": r["business_id"],
            "section": r["section"],
            "field_key": r["field_key"],
            "old_value": json.loads(r["old_value_json"]) if r["old_value_json"] is not None else None,
            "new_value": json.loads(r["new_value_json"]) if r["new_value_json"] is not None else None,
            "source_type": r["source_type"],
            "confirmed": bool(r["confirmed"]),
            "updated_by": r["updated_by"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def set_consent_revoked(business_id: str, revoked: bool) -> Dict[str, Any]:
    now = _utc_now()
    with db.get_connection() as conn:
        exists = conn.execute(
            "SELECT 1 FROM ai_business_profiles WHERE business_id = ?",
            (business_id,),
        ).fetchone()
        if exists is None:
            conn.execute(
                """
                INSERT INTO ai_business_profiles (business_id, consent_revoked, consent_updated_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (business_id, 1 if revoked else 0, now, now),
            )
        else:
            conn.execute(
                """
                UPDATE ai_business_profiles
                SET consent_revoked = ?, consent_updated_at = ?, updated_at = ?
                WHERE business_id = ?
                """,
                (1 if revoked else 0, now, now, business_id),
            )
    return get_profile(business_id)


def is_consent_active(business_id: str) -> bool:
    """Return True unless the business has explicitly revoked AI consent."""
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT consent_revoked FROM ai_business_profiles WHERE business_id = ?",
            (business_id,),
        ).fetchone()
    if row is None:
        return True
    return not bool(row["consent_revoked"])


def record_project_estimate(
    business_id: str,
    project_name: str,
    *,
    labour: float = 0.0,
    materials: float = 0.0,
    transportation: float = 0.0,
    equipment: float = 0.0,
    overhead: float = 0.0,
    contingency_pct: float = 10.0,
    quoted_price: float = 0.0,
    actual_cost: Optional[float] = None,
    currency: str = "INR",
    status: str = "planned",
    source_type: str = "user_confirmed",
    confirmed: bool = True,
) -> Dict[str, Any]:
    """Persist a project estimate using exact integer minor units."""
    if source_type == "ai_suggested" and confirmed:
        raise ValueError("AI-suggested estimates cannot be marked confirmed without user verification.")

    labour_m = _to_minor_units(labour)
    materials_m = _to_minor_units(materials)
    transport_m = _to_minor_units(transportation)
    equip_m = _to_minor_units(equipment)
    overhead_m = _to_minor_units(overhead)
    base_m = labour_m + materials_m + transport_m + equip_m + overhead_m
    contingency_m = int(
        (Decimal(base_m) * Decimal(str(contingency_pct)) / Decimal("100"))
        .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    est_m = base_m + contingency_m
    quote_m = _to_minor_units(quoted_price)
    actual_m = _to_minor_units(actual_cost) if actual_cost is not None else None
    now = _utc_now()

    with db.get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO ai_project_estimates (
                business_id, project_name, labour_minor, materials_minor,
                transportation_minor, equipment_minor, overhead_minor,
                contingency_pct, estimated_cost_minor, quoted_price_minor,
                actual_cost_minor, currency, status, source_type, confirmed,
                last_confirmed_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                business_id, project_name, labour_m, materials_m, transport_m,
                equip_m, overhead_m, float(contingency_pct), est_m, quote_m,
                actual_m, currency, status, source_type, 1 if confirmed else 0,
                now if confirmed else None, now, now,
            ),
        )
        row_id = cur.lastrowid
    return {
        "id": row_id,
        "business_id": business_id,
        "project_name": project_name,
        "estimated_cost_minor": est_m,
        "quoted_price_minor": quote_m,
        "actual_cost_minor": actual_m,
        "currency": currency,
        "status": status,
        "confirmed": confirmed,
    }


def list_project_estimates(business_id: str) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM ai_project_estimates WHERE business_id = ? ORDER BY id DESC",
            (business_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def retain_for_business(business_id: str, text: str, context: str = "business_learning") -> bool:
    if not is_consent_active(business_id):
        return False
    return hindsight_memory.retain(content=text, context=context, business_id=business_id)


def recall_for_business(business_id: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
    if not is_consent_active(business_id):
        return []
    return hindsight_memory.recall(query=query, limit=limit, business_id=business_id)
