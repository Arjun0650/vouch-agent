"""Copilot endpoints for monitoring, business profile, usage, and draft actions."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.auth import AuthContext, require_permission
from backend.services.actions import propose_draft_action
from backend.services.business_profile import (
    get_profile,
    get_revisions,
    list_project_estimates,
    record_project_estimate,
    set_consent_revoked,
    update_profile,
)
from backend.services.monitoring import (
    acknowledge_alert,
    evaluate_alerts,
    list_alerts,
    record_alerts,
    resolve_alert,
)
from backend.services.portal import normalize_portal
from backend.services.usage import usage_tracker

router = APIRouter(prefix="/copilot", tags=["copilot"])


class ProfileUpdate(BaseModel):
    preferences: Dict[str, Any]
    section: str = "preferences"
    source_type: str = "user_confirmed"
    confirmed: bool = True


class ConsentUpdate(BaseModel):
    revoked: bool


class ProjectEstimateRequest(BaseModel):
    project_name: str
    labour: float = 0.0
    materials: float = 0.0
    transportation: float = 0.0
    equipment: float = 0.0
    overhead: float = 0.0
    contingency_pct: float = 10.0
    quoted_price: float = 0.0
    actual_cost: Optional[float] = None
    currency: str = "INR"
    status: str = "planned"


class DraftActionRequest(BaseModel):
    action_type: str
    payload: Dict[str, Any]
    consent_granted: bool = False


class AlertCheckRequest(BaseModel):
    overdue_bills: int = 0
    overdue_receivables: int = 0
    cash_runway_days: Optional[float] = None
    spend_change_pct: Optional[float] = None
    project_overrun_pct: Optional[float] = None
    budget_deviation_pct: Optional[float] = None
    upcoming_milestones_due_7d: int = 0
    expected_vs_actual_margin_gap_pct: Optional[float] = None
    entity_ref: str = ""
    persist: bool = True


@router.get("/usage")
def get_usage(ctx: AuthContext = Depends(require_permission("ai:read"))):
    portal = normalize_portal(ctx.portal)
    return {
        "business_id": ctx.business_id,
        "portal": portal,
        **usage_tracker.get_usage(ctx.business_id, portal),
    }


@router.get("/profile")
def read_profile(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return get_profile(ctx.business_id)


@router.post("/profile")
def write_profile(
    body: ProfileUpdate,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    try:
        return update_profile(
            ctx.business_id,
            body.preferences,
            section=body.section,
            source_type=body.source_type,
            confirmed=body.confirmed,
            updated_by=ctx.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/profile/revisions")
def read_profile_revisions(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return {"business_id": ctx.business_id, "revisions": get_revisions(ctx.business_id)}


@router.post("/consent")
def update_consent(
    body: ConsentUpdate,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    return set_consent_revoked(ctx.business_id, body.revoked)


@router.get("/projects/estimates")
def get_estimates(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return {"business_id": ctx.business_id, "estimates": list_project_estimates(ctx.business_id)}


@router.post("/projects/estimates", status_code=201)
def create_estimate(
    body: ProjectEstimateRequest,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    return record_project_estimate(ctx.business_id, **body.model_dump())


@router.post("/alerts/evaluate")
def check_alerts(
    body: AlertCheckRequest,
    ctx: AuthContext = Depends(require_permission("ai:read")),
):
    metrics = body.model_dump(exclude={"persist"})
    alerts = evaluate_alerts(ctx.business_id, metrics)
    if body.persist and alerts:
        alerts = record_alerts(ctx.business_id, alerts)
    return {
        "business_id": ctx.business_id,
        "alerts": alerts,
    }


@router.get("/alerts")
def get_alerts(
    status: Optional[str] = None,
    ctx: AuthContext = Depends(require_permission("ai:read")),
):
    return {"business_id": ctx.business_id, "alerts": list_alerts(ctx.business_id, status=status)}


@router.post("/alerts/{alert_id}/acknowledge")
def ack_alert(
    alert_id: int,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    updated = acknowledge_alert(ctx.business_id, alert_id, ctx.user_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Alert {alert_id} was not found.")
    return updated


@router.post("/alerts/{alert_id}/resolve")
def close_alert(
    alert_id: int,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    updated = resolve_alert(ctx.business_id, alert_id, ctx.user_id)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Alert {alert_id} was not found.")
    return updated


@router.post("/actions/propose")
def propose_action(
    body: DraftActionRequest,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    return propose_draft_action(
        action_type=body.action_type,
        payload=body.payload,
        consent_granted=body.consent_granted,
        business_id=ctx.business_id,
    )
