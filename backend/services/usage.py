"""Per-tenant LLM usage tracking and quota enforcement."""

from __future__ import annotations

import os
import threading
from collections import defaultdict
from datetime import date
from typing import Dict

from fastapi import HTTPException


class UsageTracker:
    """In-memory per-business daily LLM request counter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: Dict[tuple, int] = defaultdict(int)

    def daily_limit(self) -> int:
        raw = os.getenv("VOUCH_DAILY_LLM_QUOTA", "500").strip()
        try:
            return max(1, int(raw))
        except ValueError:
            return 500

    def check_and_increment(self, business_id: str) -> int:
        key = (business_id, date.today().isoformat())
        limit = self.daily_limit()
        with self._lock:
            current = self._counts[key]
            if current >= limit:
                raise HTTPException(
                    status_code=429,
                    detail=f"Daily AI usage quota ({limit}) exceeded for this business.",
                )
            self._counts[key] = current + 1
            return self._counts[key]

    def get_usage(self, business_id: str) -> Dict[str, int]:
        key = (business_id, date.today().isoformat())
        with self._lock:
            used = self._counts[key]
        return {"used_today": used, "daily_limit": self.daily_limit()}


usage_tracker = UsageTracker()
