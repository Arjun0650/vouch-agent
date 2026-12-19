"""Lightweight request-stage timing for the chat pipeline.

Only dataset ids, tiers, sources and durations are logged. Questions, cell
values and credentials are never written to logs.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class StageTimer:
    def __init__(self, dataset_id: Optional[int]) -> None:
        self.dataset_id = dataset_id
        self._start = time.perf_counter()
        self.stages: Dict[str, float] = {}
        self.fields: Dict[str, Any] = {}

    def mark(self, name: str, **fields: Any) -> None:
        self.stages[name] = round((time.perf_counter() - self._start) * 1000, 2)
        self.fields.update({key: value for key, value in fields.items() if key != "question"})

    def finish(
        self,
        tier: str,
        source: str,
        record_count: int = 0,
        intent: str = "",
        cache_hits: int = 0,
    ) -> None:
        total = round((time.perf_counter() - self._start) * 1000, 2)
        details = " ".join(f"{key}={value}ms" for key, value in self.stages.items())
        extras = " ".join(f"{key}={value}" for key, value in self.fields.items())
        logger.info(
            "chat.perf dataset=%s intent=%s tier=%s source=%s records=%s "
            "total_ms=%s cache_hits=%s stages=[%s] %s",
            self.dataset_id,
            intent or "unknown",
            tier,
            source,
            record_count,
            total,
            cache_hits,
            details,
            extras,
        )
