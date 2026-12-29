"""Portal-aware context and CORS helpers for all four Vouch portals."""

from __future__ import annotations

import os
from typing import List

SUPPORTED_PORTALS = {"business", "company", "ca", "admin", "local"}
_ALIASES = {"accountant": "ca", "vendor": "business"}


def normalize_portal(portal: str) -> str:
    cleaned = (portal or "business").strip().lower()
    cleaned = _ALIASES.get(cleaned, cleaned)
    return cleaned if cleaned in SUPPORTED_PORTALS else "business"


def allowed_origins() -> List[str]:
    extra = [
        o.strip()
        for o in os.getenv("VOUCH_ALLOWED_ORIGINS", "").split(",")
        if o.strip()
    ]
    defaults = ["http://localhost:5173", "http://localhost:8100"]
    return list(dict.fromkeys(defaults + extra))
