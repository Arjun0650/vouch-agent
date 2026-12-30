"""Authoritative, scoped consent lifecycle and revocation-epoch guards (AI-14).

Distinguishes:
- unknown     : no consent decision recorded (does NOT imply consent in strict mode)
- granted     : explicitly granted and unexpired
- revoked     : explicitly revoked (increments revocation_epoch)
- expired     : grant timestamp passed expires_at
- unavailable : consent store/authority could not be read (fail closed)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException

import db

CONSENT_SCOPES = {
    "memory",
    "external_llm",
    "background_job",
    "document_processing",
    "draft_action",
}
VALID_CONSENT_STATUSES = {"unknown", "granted", "revoked", "expired"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_str() -> str:
    return _utc_now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class ConsentRecord:
    business_id: str
    scope: str
    status: str  # unknown | granted | revoked | expired | unavailable
    consent_version: str = "1.0"
    revocation_epoch: int = 0
    expires_at: Optional[str] = None
    source_authority: str = "local"
    updated_at: Optional[str] = None


def set_consent_record(
    business_id: str,
    scope: str,
    status: str,
    *,
    consent_version: str = "1.0",
    expires_at: Optional[str] = None,
    source_authority: str = "local",
    updated_by: str = "user",
) -> ConsentRecord:
    """Persist a scoped consent state transition, bumping epoch on revocation."""
    if scope not in CONSENT_SCOPES:
        raise ValueError(f"Unsupported consent scope: {scope}")
    if status not in VALID_CONSENT_STATUSES:
        raise ValueError(f"Unsupported consent status: {status}")

    now = _utc_str()
    with db.get_connection() as conn:
        existing = conn.execute(
            "SELECT revocation_epoch FROM ai_consent_records WHERE business_id = ? AND scope = ?",
            (business_id, scope),
        ).fetchone()
        epoch = int(existing["revocation_epoch"]) if existing else 0
        if status == "revoked":
            epoch += 1

        conn.execute(
            """
            INSERT INTO ai_consent_records (
                business_id, scope, status, consent_version, revocation_epoch,
                expires_at, source_authority, updated_by, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(business_id, scope) DO UPDATE SET
                status = excluded.status,
                consent_version = excluded.consent_version,
                revocation_epoch = excluded.revocation_epoch,
                expires_at = excluded.expires_at,
                source_authority = excluded.source_authority,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (business_id, scope, status, consent_version, epoch, expires_at, source_authority, updated_by, now),
        )
    return ConsentRecord(
        business_id=business_id,
        scope=scope,
        status=status,
        consent_version=consent_version,
        revocation_epoch=epoch,
        expires_at=expires_at,
        source_authority=source_authority,
        updated_at=now,
    )


def get_consent_record(business_id: str, scope: str) -> ConsentRecord:
    """Fetch scoped consent state; fails closed as 'unavailable' on DB errors."""
    if scope not in CONSENT_SCOPES:
        raise ValueError(f"Unsupported consent scope: {scope}")
    try:
        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM ai_consent_records WHERE business_id = ? AND scope = ?",
                (business_id, scope),
            ).fetchone()
    except Exception:
        return ConsentRecord(business_id=business_id, scope=scope, status="unavailable")

    if row is None:
        return ConsentRecord(business_id=business_id, scope=scope, status="unknown")

    status = str(row["status"])
    expires_at = row["expires_at"]
    if status == "granted" and expires_at:
        parsed = _parse_ts(expires_at)
        if parsed is None or parsed <= _utc_now():
            status = "expired"

    return ConsentRecord(
        business_id=business_id,
        scope=scope,
        status=status,
        consent_version=str(row["consent_version"]),
        revocation_epoch=int(row["revocation_epoch"]),
        expires_at=expires_at,
        source_authority=str(row["source_authority"]),
        updated_at=row["updated_at"],
    )


def require_scoped_consent(
    business_id: str,
    scope: str,
    *,
    expected_epoch: Optional[int] = None,
) -> ConsentRecord:
    """Strict fail-closed scoped consent check.

    Absence of a revocation record does NOT imply consent: status must be
    explicitly 'granted', unexpired, and match expected_epoch when provided.
    """
    record = get_consent_record(business_id, scope)
    if record.status == "unavailable":
        raise HTTPException(
            status_code=503,
            detail=f"Consent authority unavailable for scope '{scope}'; failing closed.",
        )
    if record.status == "revoked":
        raise HTTPException(
            status_code=403,
            detail=f"Consent revoked for scope '{scope}'.",
        )
    if record.status == "expired":
        raise HTTPException(
            status_code=403,
            detail=f"Consent expired for scope '{scope}'.",
        )
    if record.status != "granted":
        raise HTTPException(
            status_code=403,
            detail=f"Explicitly granted consent is required for scope '{scope}' (status={record.status}).",
        )
    if expected_epoch is not None and record.revocation_epoch != expected_epoch:
        raise HTTPException(
            status_code=403,
            detail=f"Consent epoch mismatch for scope '{scope}' (stale authorization rejected).",
        )
    return record


def require_explicit_consent(consent_granted: bool, action_name: str) -> None:
    """Ensure state-changing or sensitive AI actions have explicit user consent."""
    if not consent_granted:
        raise HTTPException(
            status_code=403,
            detail=f"Explicit user consent is required to perform: {action_name}.",
        )


def require_authoritative_consent(business_id: str, consent_granted: bool, action_name: str) -> None:
    """Enforce both explicit request confirmation and durable backend revocation state."""
    from backend.services.business_profile import is_consent_active

    if not is_consent_active(business_id):
        raise HTTPException(
            status_code=403,
            detail=f"AI consent has been revoked for this business; cannot perform: {action_name}.",
        )
    require_explicit_consent(consent_granted, action_name)
