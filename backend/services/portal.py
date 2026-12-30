"""Portal-aware context, capability boundaries, and CORS helpers for all four Vouch portals.

Enforces strict tenant and portal permission boundaries — in particular, Admin
must NOT receive unrestricted customer financial data access.
"""

from __future__ import annotations

import os
from typing import Dict, List, Set

from fastapi import HTTPException

SUPPORTED_PORTALS = {"business", "company", "ca", "admin", "local"}
_ALIASES = {"accountant": "ca", "vendor": "business"}

PORTAL_CAPABILITIES: Dict[str, Set[str]] = {
    "business": {
        "financial_guidance",
        "project_feasibility",
        "cost_estimation",
        "customer_payment_reliability",
        "draft_actions",
    },
    "company": {
        "budget_monitoring",
        "project_monitoring",
        "procurement_intelligence",
        "expenditure_risk",
        "financial_performance",
        "draft_actions",
    },
    "ca": {
        "authorized_client_insights",
        "document_completeness",
        "compliance_assistance",
        "anomaly_identification",
        "draft_actions",
    },
    "admin": {
        "operational_intelligence",
        "ai_usage_metrics",
        "service_health",
        "platform_analytics",
        # Explicitly excludes unrestricted customer financial access.
    },
    "local": {
        "financial_guidance",
        "project_feasibility",
        "cost_estimation",
        "customer_payment_reliability",
        "budget_monitoring",
        "project_monitoring",
        "procurement_intelligence",
        "expenditure_risk",
        "financial_performance",
        "authorized_client_insights",
        "document_completeness",
        "compliance_assistance",
        "anomaly_identification",
        "operational_intelligence",
        "ai_usage_metrics",
        "service_health",
        "platform_analytics",
        "draft_actions",
    },
}


def normalize_portal(portal: str) -> str:
    cleaned = (portal or "business").strip().lower()
    cleaned = _ALIASES.get(cleaned, cleaned)
    return cleaned if cleaned in SUPPORTED_PORTALS else "business"


def portal_has_capability(portal: str, capability: str) -> bool:
    norm = normalize_portal(portal)
    return capability in PORTAL_CAPABILITIES.get(norm, set())


def require_portal_capability(portal: str, capability: str) -> None:
    norm = normalize_portal(portal)
    if not portal_has_capability(norm, capability):
        raise HTTPException(
            status_code=403,
            detail=f"Portal '{norm}' is not authorized for capability '{capability}'.",
        )


def allowed_origins() -> List[str]:
    extra = [
        o.strip()
        for o in os.getenv("VOUCH_ALLOWED_ORIGINS", "").split(",")
        if o.strip()
    ]
    defaults = ["http://localhost:5173", "http://localhost:8100"]
    return list(dict.fromkeys(defaults + extra))
