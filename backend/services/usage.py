"""Durable, tenant- and portal-scoped LLM usage tracking and quota enforcement.

Uses SQLite IMMEDIATE transactions for atomic concurrent updates across requests
and restarts. Fails closed (HTTP 503) if quota state cannot be verified.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from typing import Dict, Optional

from fastapi import HTTPException

import db


def _utc_date() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class UsageTracker:
    """Persistent per-(business_id, portal, utc_date) daily LLM request counter."""

    def daily_limit(self) -> int:
        raw = os.getenv("VOUCH_DAILY_LLM_QUOTA", "500").strip()
        try:
            return max(1, int(raw))
        except ValueError:
            return 500

    def check_and_increment(
        self,
        business_id: str,
        portal: str = "business",
        *,
        idempotency_key: Optional[str] = None,
        model: str = "",
        usage_date: Optional[str] = None,
    ) -> int:
        day = usage_date or _utc_date()
        limit = self.daily_limit()
        now = _utc_now()
        clean_portal = (portal or "business").strip().lower()

        conn = None
        try:
            conn = sqlite3.connect(db.DB_PATH, timeout=10.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")

            if idempotency_key:
                seen = conn.execute(
                    "SELECT 1 FROM ai_usage_events WHERE business_id = ? AND idempotency_key = ?",
                    (business_id, idempotency_key),
                ).fetchone()
                if seen is not None:
                    row = conn.execute(
                        """
                        SELECT request_count FROM ai_usage_quotas
                        WHERE business_id = ? AND portal = ? AND usage_date = ?
                        """,
                        (business_id, clean_portal, day),
                    ).fetchone()
                    conn.execute("COMMIT")
                    return int(row["request_count"]) if row else 0

            row = conn.execute(
                """
                SELECT request_count FROM ai_usage_quotas
                WHERE business_id = ? AND portal = ? AND usage_date = ?
                """,
                (business_id, clean_portal, day),
            ).fetchone()
            current = int(row["request_count"]) if row else 0

            if current >= limit:
                conn.execute("ROLLBACK")
                raise HTTPException(
                    status_code=429,
                    detail=f"Daily AI usage quota ({limit}) exceeded for this business and portal.",
                )

            new_count = current + 1
            if row is None:
                conn.execute(
                    """
                    INSERT INTO ai_usage_quotas (business_id, portal, usage_date, request_count, daily_limit, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (business_id, clean_portal, day, new_count, limit, now),
                )
            else:
                conn.execute(
                    """
                    UPDATE ai_usage_quotas
                    SET request_count = ?, daily_limit = ?, updated_at = ?
                    WHERE business_id = ? AND portal = ? AND usage_date = ?
                    """,
                    (new_count, limit, now, business_id, clean_portal, day),
                )

            if idempotency_key:
                conn.execute(
                    """
                    INSERT INTO ai_usage_events (business_id, portal, usage_date, idempotency_key, model, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (business_id, clean_portal, day, idempotency_key, model, now),
                )

            conn.execute("COMMIT")
            return new_count
        except HTTPException:
            raise
        except Exception as exc:
            if conn is not None:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
            # Fail closed: never allow unmetered usage when quota state cannot be verified.
            raise HTTPException(
                status_code=503,
                detail="Usage quota store unavailable; request rejected to enforce limits.",
            ) from exc
        finally:
            if conn is not None:
                conn.close()

    def get_usage(
        self,
        business_id: str,
        portal: str = "business",
        *,
        usage_date: Optional[str] = None,
    ) -> Dict[str, int]:
        day = usage_date or _utc_date()
        clean_portal = (portal or "business").strip().lower()
        try:
            with db.get_connection() as conn:
                row = conn.execute(
                    """
                    SELECT request_count FROM ai_usage_quotas
                    WHERE business_id = ? AND portal = ? AND usage_date = ?
                    """,
                    (business_id, clean_portal, day),
                ).fetchone()
            used = int(row["request_count"]) if row else 0
            return {"used_today": used, "daily_limit": self.daily_limit()}
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Usage quota store unavailable.",
            ) from exc


usage_tracker = UsageTracker()
