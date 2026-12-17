"""Dataset source abstraction.

CSVSource is the current implementation. It delegates loading and caching to
the existing DatasetCache so all previous performance behaviour is preserved.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Protocol

import pandas as pd

from backend.services.cache import cache


@dataclass
class DatasetView:
    frame: pd.DataFrame
    metadata: Dict[str, Any]
    source_type: str = "csv"
    cache_hit: bool = False


class DataSource(Protocol):
    def load(self, dataset: Dict[str, Any]) -> DatasetView:
        ...


class CSVSource:
    """Loads an uploaded CSV through the shared dataset cache."""

    def load(self, dataset: Dict[str, Any]) -> DatasetView:
        frame, hit = cache.frame(dataset, return_hit=True)
        return DatasetView(frame=frame, metadata=dataset, cache_hit=hit)


_SOURCE = CSVSource()


def get_source(dataset: Dict[str, Any]) -> DataSource:
    """Return the source for a dataset record.

    Future Vouch entities (invoices, bills, payments, ledger, etc.) can be
    routed here by a ``source_type`` field without touching analysis code.
    """
    source_type = str(dataset.get("source_type") or "csv").lower()
    if source_type == "csv":
        return _SOURCE
    # Unknown source types fall back to the safe CSV path rather than guessing.
    return _SOURCE


def load_view(dataset: Dict[str, Any]) -> DatasetView:
    return get_source(dataset).load(dataset)
