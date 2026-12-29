"""Provider-neutral model routing for Vouch AI."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSelection:
    provider: str
    model: str
    tier: str


def select_model(tier: str = "complex", portal: str = "business") -> ModelSelection:
    """Select the appropriate model for the query tier and portal."""
    default_model = os.getenv("LLM_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    fast_model = os.getenv("LLM_FAST_MODEL", default_model).strip() or default_model
    base_url = os.getenv("LLM_BASE_URL", "").lower()
    provider = "gemini" if "generativelanguage.googleapis.com" in base_url or "gemini" in default_model.lower() else "openai_compatible"

    if tier == "simple":
        return ModelSelection(provider="local", model="pandas-deterministic", tier=tier)
    if tier == "moderate":
        return ModelSelection(provider=provider, model=fast_model, tier=tier)
    return ModelSelection(provider=provider, model=default_model, tier=tier)
