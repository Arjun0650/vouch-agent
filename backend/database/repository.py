"""Provider-independent persistence repository abstraction (AI-14).

Preserves the existing SQLite implementation for isolated local development and
prepares a clean switching boundary for a future PostgreSQL implementation once
a driver (psycopg/asyncpg) and DBA-approved migrations are available.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Protocol

from backend.database.schema import SCHEMA_VERSION
from backend.services.business_profile import (
    get_profile,
    get_revisions,
    list_project_estimates,
    record_project_estimate,
    update_profile,
)
from backend.services.consent import ConsentRecord, get_consent_record, set_consent_record
from backend.services.monitoring import acknowledge_alert, list_alerts, record_alerts, resolve_alert
from backend.services.proactive_jobs import get_job
from backend.services.usage import usage_tracker


class AIRepository(Protocol):
    schema_version: str

    def get_profile(self, business_id: str) -> Dict[str, Any]: ...
    def update_profile(self, business_id: str, updates: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]: ...
    def get_revisions(self, business_id: str, limit: int = 50) -> List[Dict[str, Any]]: ...
    def record_estimate(self, business_id: str, project_name: str, **kwargs: Any) -> Dict[str, Any]: ...
    def list_estimates(self, business_id: str) -> List[Dict[str, Any]]: ...
    def get_usage(self, business_id: str, portal: str = "business") -> Dict[str, int]: ...
    def increment_usage(self, business_id: str, portal: str = "business", **kwargs: Any) -> int: ...
    def record_alerts(self, business_id: str, alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]: ...
    def list_alerts(self, business_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]: ...
    def acknowledge_alert(self, business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]: ...
    def resolve_alert(self, business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]: ...
    def get_job(self, business_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]: ...
    def get_consent(self, business_id: str, scope: str) -> ConsentRecord: ...
    def set_consent(self, business_id: str, scope: str, status: str, **kwargs: Any) -> ConsentRecord: ...


class SQLiteAIRepository:
    """Local development repository backed by existing SQLite tables."""

    schema_version = SCHEMA_VERSION

    def get_profile(self, business_id: str) -> Dict[str, Any]:
        return get_profile(business_id)

    def update_profile(self, business_id: str, updates: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return update_profile(business_id, updates, **kwargs)

    def get_revisions(self, business_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        return get_revisions(business_id, limit=limit)

    def record_estimate(self, business_id: str, project_name: str, **kwargs: Any) -> Dict[str, Any]:
        return record_project_estimate(business_id, project_name, **kwargs)

    def list_estimates(self, business_id: str) -> List[Dict[str, Any]]:
        return list_project_estimates(business_id)

    def get_usage(self, business_id: str, portal: str = "business") -> Dict[str, int]:
        return usage_tracker.get_usage(business_id, portal)

    def increment_usage(self, business_id: str, portal: str = "business", **kwargs: Any) -> int:
        return usage_tracker.check_and_increment(business_id, portal, **kwargs)

    def record_alerts(self, business_id: str, alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return record_alerts(business_id, alerts)

    def list_alerts(self, business_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
        return list_alerts(business_id, status=status)

    def acknowledge_alert(self, business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]:
        return acknowledge_alert(business_id, alert_id, actor)

    def resolve_alert(self, business_id: str, alert_id: int, actor: str) -> Optional[Dict[str, Any]]:
        return resolve_alert(business_id, alert_id, actor)

    def get_job(self, business_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
        return get_job(business_id, idempotency_key)

    def get_consent(self, business_id: str, scope: str) -> ConsentRecord:
        return get_consent_record(business_id, scope)

    def set_consent(self, business_id: str, scope: str, status: str, **kwargs: Any) -> ConsentRecord:
        return set_consent_record(business_id, scope, status, **kwargs)


def get_repository() -> AIRepository:
    """Return the configured repository backend; fail closed for inactive backends."""
    backend = os.getenv("VOUCH_DB_BACKEND", "sqlite").strip().lower()
    if backend == "sqlite":
        return SQLiteAIRepository()
    if backend == "postgres":
        raise RuntimeError(
            "PostgreSQL backend is not activated in this environment "
            "(requires approved driver installation and DBA-reviewed migration)."
        )
    raise RuntimeError(f"Unsupported VOUCH_DB_BACKEND: {backend!r}")
