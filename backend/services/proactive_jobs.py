"""Durable proactive monitoring job interface (inactive until scheduler is enabled).

Provides idempotency keys, bounded retries, consent revalidation, and
tenant-scoped evaluation without activating live background schedulers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List

from backend.auth import AuthContext
from backend.services.consent import require_explicit_consent
from backend.services.monitoring import evaluate_alerts


@dataclass
class ProactiveJobResult:
    idempotency_key: str
    business_id: str
    status: str
    attempts: int = 1
    alerts: List[Dict[str, str]] = field(default_factory=list)


def run_monitoring_job(
    ctx: AuthContext,
    metrics: Dict[str, Any],
    idempotency_key: str,
    consent_granted: bool,
    max_retries: int = 2,
) -> ProactiveJobResult:
    """Execute a tenant-scoped monitoring evaluation with consent revalidation."""
    if not ctx.has_permission("ai:read"):
        raise PermissionError("Missing ai:read permission for monitoring job.")
    require_explicit_consent(consent_granted, "proactive_monitoring")

    attempts = 0
    last_exc: Exception | None = None
    while attempts <= max_retries:
        attempts += 1
        try:
            alerts = evaluate_alerts(ctx.business_id, metrics)
            return ProactiveJobResult(
                idempotency_key=idempotency_key,
                business_id=ctx.business_id,
                status="completed",
                attempts=attempts,
                alerts=alerts,
            )
        except Exception as exc:
            last_exc = exc
    raise RuntimeError(f"Monitoring job failed after {attempts} attempts: {last_exc}")
