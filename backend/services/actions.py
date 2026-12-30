"""Controlled AI action proposals (draft-only, consent-gated)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException

from backend.services.consent import require_authoritative_consent

ALLOWED_DRAFT_ACTIONS = {
    "create_draft_bill",
    "create_draft_invoice",
    "create_draft_journal",
    "create_draft_quotation",
    "create_expenditure_request",
    "extract_document_draft",
    "transcribe_voice_draft",
    "flag_for_review",
}


def propose_draft_action(
    action_type: str,
    payload: Dict[str, Any],
    consent_granted: bool,
    business_id: str,
) -> Dict[str, Any]:
    """Build a draft-only action proposal after verifying explicit user consent."""
    if action_type not in ALLOWED_DRAFT_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Action '{action_type}' is not permitted. Only draft/review actions are allowed.",
        )

    require_authoritative_consent(business_id, consent_granted, action_type)

    return {
        "status": "draft_proposed",
        "business_id": business_id,
        "action_type": action_type,
        "requires_final_approval_in_vouch": True,
        "payload": payload,
    }
