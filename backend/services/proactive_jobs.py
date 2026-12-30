"""Durable proactive monitoring job interface (inactive until scheduler is enabled).

Tracks execution state in SQLite (ai_jobs) with:
- Atomic job claiming & worker ownership (BEGIN IMMEDIATE)
- Execution leases & interrupted-job recovery
- Cancellation
- Bounded retries with retry scheduling (next_retry_at)
- Tenant-scoped idempotency keys & duplicate execution prevention
- Authoritative consent & revocation-epoch revalidation

Does NOT activate a live background scheduler or send external notifications.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import db
from backend.auth import AuthContext
from backend.services.consent import require_authoritative_consent, require_scoped_consent
from backend.services.monitoring import evaluate_alerts, record_alerts


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _utc_str() -> str:
    return _fmt(_utc_now())


@dataclass
class ProactiveJobResult:
    idempotency_key: str
    business_id: str
    status: str
    attempts: int = 1
    alerts: List[Dict[str, Any]] = field(default_factory=list)
    reused: bool = False


def get_job(business_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM ai_jobs WHERE business_id = ? AND idempotency_key = ?",
            (business_id, idempotency_key),
        ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["result"] = json.loads(data["result_json"]) if data.get("result_json") else None
    return data


def claim_job(
    business_id: str,
    idempotency_key: str,
    owner_id: str,
    *,
    job_type: str = "monitoring_evaluation",
    lease_seconds: int = 60,
    max_retries: int = 2,
    consent_epoch: int = 0,
) -> Optional[Dict[str, Any]]:
    """Atomically claim a job with an execution lease. Returns None if already claimed/done."""
    now_dt = _utc_now()
    now = _fmt(now_dt)
    lease_until = _fmt(now_dt + timedelta(seconds=max(5, lease_seconds)))

    conn = sqlite3.connect(db.DB_PATH, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM ai_jobs WHERE business_id = ? AND idempotency_key = ?",
            (business_id, idempotency_key),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO ai_jobs (
                    business_id, idempotency_key, job_type, status, attempts,
                    max_retries, owner_id, lease_expires_at, consent_epoch, created_at, updated_at
                ) VALUES (?, ?, ?, 'running', 0, ?, ?, ?, ?, ?, ?)
                """,
                (business_id, idempotency_key, job_type, max(0, max_retries), owner_id, lease_until, consent_epoch, now, now),
            )
            claimed = conn.execute(
                "SELECT * FROM ai_jobs WHERE business_id = ? AND idempotency_key = ?",
                (business_id, idempotency_key),
            ).fetchone()
            conn.execute("COMMIT")
            return dict(claimed)

        if row["status"] in ("completed", "cancelled"):
            conn.execute("COMMIT")
            return None

        if row["status"] == "running" and row["lease_expires_at"] and row["lease_expires_at"] > now:
            conn.execute("COMMIT")
            return None

        conn.execute(
            """
            UPDATE ai_jobs
            SET status = 'running', owner_id = ?, lease_expires_at = ?, updated_at = ?
            WHERE business_id = ? AND idempotency_key = ?
            """,
            (owner_id, lease_until, now, business_id, idempotency_key),
        )
        claimed = conn.execute(
            "SELECT * FROM ai_jobs WHERE business_id = ? AND idempotency_key = ?",
            (business_id, idempotency_key),
        ).fetchone()
        conn.execute("COMMIT")
        return dict(claimed)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


def recover_expired_leases(business_id: Optional[str] = None) -> int:
    """Return interrupted running jobs whose execution lease expired back to pending."""
    now = _utc_str()
    with db.get_connection() as conn:
        if business_id is not None:
            cur = conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'pending', owner_id = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE business_id = ? AND status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
                """,
                (now, business_id, now),
            )
        else:
            cur = conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'pending', owner_id = NULL, lease_expires_at = NULL, updated_at = ?
                WHERE status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?
                """,
                (now, now),
            )
        return int(cur.rowcount)


def cancel_job(business_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
    now = _utc_str()
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE ai_jobs
            SET status = 'cancelled', owner_id = NULL, lease_expires_at = NULL,
                cancelled_at = ?, updated_at = ?
            WHERE business_id = ? AND idempotency_key = ? AND status NOT IN ('completed', 'cancelled')
            """,
            (now, now, business_id, idempotency_key),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM ai_jobs WHERE business_id = ? AND idempotency_key = ?",
            (business_id, idempotency_key),
        ).fetchone()
    return dict(row) if row else None


def run_monitoring_job(
    ctx: AuthContext,
    metrics: Dict[str, Any],
    idempotency_key: str,
    consent_granted: bool,
    max_retries: int = 2,
    job_type: str = "monitoring_evaluation",
    evaluator: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
    *,
    owner_id: str = "worker-local",
    expected_consent_epoch: Optional[int] = None,
) -> ProactiveJobResult:
    """Execute a tenant-scoped monitoring job with durable idempotency, leases, and consent checks."""
    if not ctx.has_permission("ai:read"):
        raise PermissionError("Missing ai:read permission for monitoring job.")

    if expected_consent_epoch is not None:
        require_scoped_consent(ctx.business_id, "background_job", expected_epoch=expected_consent_epoch)
    else:
        require_authoritative_consent(ctx.business_id, consent_granted, "proactive_monitoring")

    existing = get_job(ctx.business_id, idempotency_key)
    if existing and existing["status"] == "completed":
        alerts = (existing.get("result") or {}).get("alerts", [])
        return ProactiveJobResult(
            idempotency_key=idempotency_key,
            business_id=ctx.business_id,
            status="completed",
            attempts=int(existing["attempts"]),
            alerts=alerts,
            reused=True,
        )
    if existing and existing["status"] == "cancelled":
        return ProactiveJobResult(
            idempotency_key=idempotency_key,
            business_id=ctx.business_id,
            status="cancelled",
            attempts=int(existing["attempts"]),
            alerts=[],
            reused=True,
        )

    claimed = claim_job(
        ctx.business_id,
        idempotency_key,
        owner_id,
        job_type=job_type,
        max_retries=max_retries,
        consent_epoch=expected_consent_epoch or 0,
    )
    if claimed is None:
        refreshed = get_job(ctx.business_id, idempotency_key)
        status = refreshed["status"] if refreshed else "running"
        return ProactiveJobResult(
            idempotency_key=idempotency_key,
            business_id=ctx.business_id,
            status=status,
            attempts=int(refreshed["attempts"]) if refreshed else 0,
            alerts=(refreshed.get("result") or {}).get("alerts", []) if refreshed else [],
            reused=True,
        )

    eval_fn = evaluator or evaluate_alerts
    attempts = 0
    last_exc: Exception | None = None
    while attempts <= max(0, max_retries):
        attempts += 1
        try:
            raw_alerts = eval_fn(ctx.business_id, metrics)
            persisted_alerts = record_alerts(ctx.business_id, raw_alerts)
            payload = {"alerts": persisted_alerts}
            with db.get_connection() as conn:
                conn.execute(
                    """
                    UPDATE ai_jobs
                    SET status = 'completed', attempts = ?, last_error = NULL,
                        owner_id = NULL, lease_expires_at = NULL, next_retry_at = NULL,
                        result_json = ?, updated_at = ?
                    WHERE business_id = ? AND idempotency_key = ?
                    """,
                    (attempts, json.dumps(payload), _utc_str(), ctx.business_id, idempotency_key),
                )
            return ProactiveJobResult(
                idempotency_key=idempotency_key,
                business_id=ctx.business_id,
                status="completed",
                attempts=attempts,
                alerts=persisted_alerts,
                reused=False,
            )
        except Exception as exc:
            last_exc = exc
            retry_at = _fmt(_utc_now() + timedelta(seconds=min(60, 2 ** attempts)))
            with db.get_connection() as conn:
                conn.execute(
                    """
                    UPDATE ai_jobs
                    SET attempts = ?, last_error = ?, next_retry_at = ?, updated_at = ?
                    WHERE business_id = ? AND idempotency_key = ?
                    """,
                    (attempts, f"{type(exc).__name__}: {exc}", retry_at, _utc_str(), ctx.business_id, idempotency_key),
                )

    with db.get_connection() as conn:
        conn.execute(
            """
            UPDATE ai_jobs
            SET status = 'failed', owner_id = NULL, lease_expires_at = NULL, updated_at = ?
            WHERE business_id = ? AND idempotency_key = ?
            """,
            (_utc_str(), ctx.business_id, idempotency_key),
        )
    raise RuntimeError(f"Monitoring job failed after {attempts} attempts: {last_exc}")
