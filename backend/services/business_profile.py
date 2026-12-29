"""Per-business profiling and tenant-isolated Hindsight memory helpers."""

from __future__ import annotations

import threading
from typing import Any, Dict, List

import hindsight_memory

_LOCK = threading.Lock()
_PROFILES: Dict[str, Dict[str, Any]] = {}


def get_profile(business_id: str) -> Dict[str, Any]:
    with _LOCK:
        return dict(_PROFILES.get(business_id, {"business_id": business_id, "preferences": {}}))


def update_profile(business_id: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    with _LOCK:
        current = _PROFILES.setdefault(
            business_id, {"business_id": business_id, "preferences": {}}
        )
        prefs = current.setdefault("preferences", {})
        prefs.update(updates)
        return dict(current)


def retain_for_business(business_id: str, text: str, context: str = "business_learning") -> bool:
    return hindsight_memory.retain(text=text, context=context, business_id=business_id)


def recall_for_business(business_id: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
    return hindsight_memory.recall(query=query, limit=limit, business_id=business_id)
