"""User consent and action-confirmation guards for Vouch AI."""

from __future__ import annotations

from fastapi import HTTPException


def require_explicit_consent(consent_granted: bool, action_name: str) -> None:
    """Ensure state-changing or sensitive AI actions have explicit user consent."""
    if not consent_granted:
        raise HTTPException(
            status_code=403,
            detail=f"Explicit user consent is required to perform: {action_name}.",
        )
