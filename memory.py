"""Vendor memory helpers built on top of the existing SQLite layer."""

from typing import List

import db


def save_memory(vendor_name: str, text: str) -> bool:
    """Save a user-taught correction or preference for a vendor.

    Returns True when a new memory was stored, False when an identical memory
    already existed. Raises ValueError for empty text or an unknown vendor.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Memory text must not be empty.")

    existing = recall_memory(vendor_name)
    if cleaned in existing:
        return False

    db.add_memory(vendor_name=vendor_name, text=cleaned)
    return True


def recall_memory(vendor_name: str) -> List[str]:
    """Recall all saved memory texts for a vendor (empty list if unknown)."""
    return db.get_memories(vendor_name=vendor_name)
