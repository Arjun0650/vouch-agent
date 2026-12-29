"""Dataset metadata persistence."""

import json
from typing import Any, Dict, List, Optional

import db

_JSON_FIELDS = ("columns_json", "dtypes_json", "missing_json")


def _row_to_dict(row: Any) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    for field in _JSON_FIELDS:
        try:
            data[field] = json.loads(data.get(field) or "null")
        except (TypeError, ValueError):
            data[field] = None
    return data


def insert_dataset(record: Dict[str, Any]) -> int:
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO datasets (
                name, original_filename, storage_path, file_size,
                row_count, column_count, columns_json, dtypes_json,
                missing_json, total_missing, duplicate_rows, completeness,
                status, business_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                record["name"],
                record["original_filename"],
                record["storage_path"],
                record["file_size"],
                record["row_count"],
                record["column_count"],
                json.dumps(record.get("columns_json", [])),
                json.dumps(record.get("dtypes_json", {})),
                json.dumps(record.get("missing_json", {})),
                record.get("total_missing", 0),
                record.get("duplicate_rows", 0),
                record.get("completeness", 100.0),
                record.get("status", "ready"),
                record.get("business_id", "vouch-ai-business"),
            ),
        )
        return int(cur.lastrowid)


def get_dataset(dataset_id: int, business_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    with db.get_connection() as conn:
        if business_id is not None:
            row = conn.execute(
                "SELECT * FROM datasets WHERE id = ? AND business_id = ?",
                (dataset_id, business_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM datasets WHERE id = ?", (dataset_id,)
            ).fetchone()
    return _row_to_dict(row)


def list_datasets(business_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        if business_id is not None:
            rows = conn.execute(
                "SELECT * FROM datasets WHERE business_id = ? ORDER BY id DESC",
                (business_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM datasets ORDER BY id DESC"
            ).fetchall()
    return [item for row in rows if (item := _row_to_dict(row)) is not None]


def delete_dataset(dataset_id: int, business_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Delete metadata and return the removed record (for file cleanup)."""
    existing = get_dataset(dataset_id, business_id=business_id)
    if existing is None:
        return None
    with db.get_connection() as conn:
        if business_id is not None:
            conn.execute(
                "DELETE FROM datasets WHERE id = ? AND business_id = ?",
                (dataset_id, business_id),
            )
        else:
            conn.execute("DELETE FROM datasets WHERE id = ?", (dataset_id,))
    return existing
