"""Filesystem storage for uploaded CSV files.

Uploaded content is written as opaque bytes. It is never evaluated, imported
or executed. Deletion is restricted to files inside the storage directory.
"""

from __future__ import annotations

import re
from pathlib import Path

STORAGE_DIR = Path(__file__).resolve().parent / "uploads"


def ensure_storage_dir() -> None:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)


def safe_filename(filename: str) -> str:
    """Return a filesystem-safe basename that keeps a .csv suffix."""
    base = Path(filename or "").name
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "dataset"
    if not base.lower().endswith(".csv"):
        base += ".csv"
    return base[:120]


def save_upload(dataset_id: int, filename: str, content: bytes) -> Path:
    ensure_storage_dir()
    target = STORAGE_DIR / f"{dataset_id}_{safe_filename(filename)}"
    with open(target, "wb") as handle:
        handle.write(content)
    return target


def delete_file(storage_path: str) -> None:
    """Delete a stored file only if it lives inside STORAGE_DIR."""
    if not storage_path:
        return
    candidate = Path(storage_path).resolve()
    root = STORAGE_DIR.resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return
    if candidate.is_file():
        candidate.unlink()


def read_upload_bytes(path: str) -> bytes:
    candidate = Path(path).resolve()
    candidate.relative_to(STORAGE_DIR.resolve())
    return candidate.read_bytes()
