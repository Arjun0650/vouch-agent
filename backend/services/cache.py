"""Bounded, thread-safe caches for dataset metadata and loaded DataFrames.

Cache keys include the SQLite path and the stored file's signature, so tests
with temporary databases and replaced files never see stale data. Writes to a
dataset invalidate its entries explicitly.
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd

import db
from backend.database import datasets as datasets_db
from backend.services import datasets as datasets_service


class DatasetCache:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._metadata: Dict[Tuple[str, int], Tuple[float, Dict[str, Any]]] = {}
        self._lists: Dict[str, Tuple[float, list]] = {}
        self._frames: "OrderedDict[Tuple[Any, ...], pd.DataFrame]" = OrderedDict()
        self._frame_hits = 0

    @staticmethod
    def _ttl() -> float:
        try:
            return max(0.0, float(os.getenv("DATASET_CACHE_TTL", "120")))
        except ValueError:
            return 120.0

    @staticmethod
    def _max_frames() -> int:
        try:
            return max(1, int(os.getenv("DATASET_FRAME_CACHE_SIZE", "6")))
        except ValueError:
            return 6

    @staticmethod
    def _db_key() -> str:
        return str(Path(db.DB_PATH).resolve())

    def metadata(self, dataset_id: int) -> Optional[Dict[str, Any]]:
        key = (self._db_key(), int(dataset_id))
        now = time.monotonic()
        with self._lock:
            hit = self._metadata.get(key)
            if hit and (self._ttl() == 0 or now - hit[0] <= self._ttl()):
                return dict(hit[1])
        dataset = datasets_db.get_dataset(int(dataset_id))
        if dataset is not None:
            with self._lock:
                self._metadata[key] = (now, dict(dataset))
        return dataset

    def dataset_list(self) -> list:
        key = self._db_key()
        now = time.monotonic()
        with self._lock:
            hit = self._lists.get(key)
            if hit and (self._ttl() == 0 or now - hit[0] <= self._ttl()):
                return list(hit[1])
        items = datasets_db.list_datasets()
        with self._lock:
            self._lists[key] = (now, list(items))
        return items

    @staticmethod
    def _signature(dataset: Dict[str, Any]) -> Tuple[Any, ...]:
        path = dataset.get("storage_path", "")
        try:
            stat = Path(path).stat()
            stamp, size = stat.st_mtime_ns, stat.st_size
        except OSError:
            stamp, size = 0, dataset.get("file_size", 0)
        return (
            DatasetCache._db_key(),
            int(dataset["id"]),
            str(path),
            stamp,
            int(size),
        )

    def frame(self, dataset: Dict[str, Any], return_hit: bool = False):
        """Return the cached DataFrame, optionally with a cache-hit flag."""
        key = self._signature(dataset)
        with self._lock:
            frame = self._frames.get(key)
            if frame is not None:
                self._frame_hits += 1
                self._frames.move_to_end(key)
                return (frame, True) if return_hit else frame
        frame = datasets_service.load_dataframe(dataset)
        with self._lock:
            self._frames[key] = frame
            self._frames.move_to_end(key)
            limit = self._max_frames()
            while len(self._frames) > limit:
                self._frames.popitem(last=False)
        return (frame, False) if return_hit else frame

    def invalidate(self, dataset_id: int) -> None:
        with self._lock:
            for key in [k for k in self._metadata if k[1] == int(dataset_id)]:
                self._metadata.pop(key, None)
            for key in [k for k in self._frames if k[1] == int(dataset_id)]:
                self._frames.pop(key, None)
            self._lists.clear()

    def invalidate_list(self) -> None:
        with self._lock:
            self._lists.clear()

    def clear(self) -> None:
        with self._lock:
            self._metadata.clear()
            self._lists.clear()
            self._frames.clear()
            self._frame_hits = 0

    def stats(self) -> Dict[str, int]:
        with self._lock:
            return {
                "metadata_entries": len(self._metadata),
                "frame_entries": len(self._frames),
                "list_entries": len(self._lists),
                "frame_hits": self._frame_hits,
            }


cache = DatasetCache()
