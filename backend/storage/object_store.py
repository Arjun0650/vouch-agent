"""Tenant-scoped object storage abstraction (local disk + future S3/object store)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB


class ObjectStore(Protocol):
    def put(self, business_id: str, key: str, data: bytes) -> str: ...
    def get(self, business_id: str, key: str) -> bytes: ...
    def delete(self, business_id: str, key: str) -> None: ...


class LocalObjectStore:
    """Tenant-scoped local filesystem store."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _safe_path(self, business_id: str, key: str) -> Path:
        clean_biz = business_id.replace("/", "_").replace("..", "_")
        clean_key = key.lstrip("/").replace("..", "_")
        return self.root / clean_biz / clean_key

    def put(self, business_id: str, key: str, data: bytes) -> str:
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError(f"Upload exceeds maximum size of {MAX_UPLOAD_BYTES} bytes.")
        target = self._safe_path(business_id, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return str(target)

    def get(self, business_id: str, key: str) -> bytes:
        target = self._safe_path(business_id, key)
        if not target.is_file():
            raise FileNotFoundError(f"Object not found: {key}")
        return target.read_bytes()

    def delete(self, business_id: str, key: str) -> None:
        target = self._safe_path(business_id, key)
        if target.is_file():
            target.unlink()


def get_object_store(default_root: Path) -> ObjectStore:
    provider = os.getenv("VOUCH_OBJECT_STORE", "local").strip().lower()
    if provider == "local":
        return LocalObjectStore(default_root)
    raise RuntimeError(f"Object store provider '{provider}' is not activated in this environment.")
