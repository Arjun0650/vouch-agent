"""Copilot endpoints for monitoring, business profile, usage, and draft actions."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.auth import AuthContext, require_permission
from backend.services.actions import propose_draft_action
from backend.services.business_profile import get_profile, update_profile
from backend.services.monitoring import evaluate_alerts
from backend.services.portal import normalize_portal
from backend.services.usage import usage_tracker

router = APIRouter(prefix="/copilot", tags=["copilot"])


class ProfileUpdate(BaseModel):
    preferences: Dict[str, Any]


class DraftActionRequest(BaseModel):
    action_type: str
    payload: Dict[str, Any]
    consent_granted: bool = False


class AlertCheckRequest(BaseModel):
    overdue_bills: int = 0
    cash_runway_days: float | None = None
    spend_change_pct: float | None = None


@router.get("/usage")
def get_usage(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return {
        "business_id": ctx.business_id,
        "portal": normalize_portal(ctx.portal),
        **usage_tracker.get_usage(ctx.business_id),
    }


@router.get("/profile")
def read_profile(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return get_profile(ctx.business_id)


@router.post("/profile")
def write_profile(
    body: ProfileUpdate,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    return update_profile(ctx.business_id, body.preferences)


@router.post("/alerts/evaluate")
def check_alerts(
    body: AlertCheckRequest,
    ctx: AuthContext = Depends(require_permission("ai:read")),
):
    return {
        "business_id": ctx.business_id,
        "alerts": evaluate_alerts(ctx.business_id, body.model_dump()),
    }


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
