"""Dataset management endpoints."""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

import hindsight_memory
from backend.auth import AuthContext, require_permission
from backend.database import datasets as datasets_db
from backend.services import datasets as datasets_service
from backend.services.cache import cache
from backend.storage import files as storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/datasets", tags=["datasets"])


@router.get("")
def list_datasets(ctx: AuthContext = Depends(require_permission("datasets:read"))):
    return [
        d for d in cache.dataset_list()
        if d.get("business_id", "vouch-ai-business") == ctx.business_id
    ]


@router.post("/upload", status_code=201)
async def upload_dataset(
    file: UploadFile = File(...),
    name: Optional[str] = Form(None),
    ctx: AuthContext = Depends(require_permission("datasets:write")),
):
    content = await file.read()
    filename = file.filename or "dataset.csv"
    try:
        datasets_service.validate_upload(filename, content)
        # Parse now so malformed CSVs never create metadata or stored files.
        datasets_service.read_csv_bytes(content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    display_name = (name or Path(filename).stem).strip()[:120] or "Untitled dataset"
    token = uuid.uuid4().hex[:12]
    stored_path = ""
    try:
        stored = storage.save_upload(token, filename, content)
        stored_path = str(stored)
        record = datasets_service.build_dataset_record(
            display_name, filename, content, stored_path
        )
        dataset_id = datasets_db.insert_dataset(record)
        cache.invalidate(dataset_id)
        cache.invalidate_list()

        # Retain a short, row-free summary of the uploaded dataset. Soft-failing.
        column_names = [str(column.get("name", "")) for column in (record.get("columns_json") or [])]
        hindsight_memory.retain(
            (
                f"Dataset '{display_name}' was uploaded with {record['row_count']} records and "
                f"{record['column_count']} columns: " + ", ".join(column_names[:20])
                + f". Missing values: {record['total_missing']}; duplicate rows: {record['duplicate_rows']}."
            ),
            context="dataset-upload",
            metadata={"source": "upload", "dataset_id": str(dataset_id)},
        )
    except ValueError as exc:
        storage.delete_file(stored_path)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        storage.delete_file(stored_path)
        logger.exception("Dataset upload failed after storage.")
        raise HTTPException(status_code=500, detail="Could not store the dataset.")

    return {"id": dataset_id, **datasets_db.get_dataset(dataset_id)}


@router.get("/{dataset_id}")
def get_dataset(dataset_id: int):
    dataset = cache.metadata(dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id} was not found.")
    return dataset


@router.get("/{dataset_id}/preview")
def preview_dataset(dataset_id: int, limit: int = 100):
    dataset = cache.metadata(dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id} was not found.")
    try:
        frame = cache.frame(dataset)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Could not read stored CSV: {exc}")
    return {
        "dataset_id": dataset_id,
        "dataset_name": dataset["name"],
        **datasets_service.preview_dataframe(frame, limit),
    }


@router.get("/{dataset_id}/profile")
def profile_dataset(dataset_id: int):
    dataset = cache.metadata(dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id} was not found.")
    return {
        "dataset_id": dataset_id,
        "name": dataset["name"],
        "status": dataset["status"],
        "row_count": dataset["row_count"],
        "column_count": dataset["column_count"],
        "columns": dataset["columns_json"],
        "dtypes": dataset["dtypes_json"],
        "missing_values": dataset["missing_json"],
        "total_missing": dataset["total_missing"],
        "duplicate_rows": dataset["duplicate_rows"],
        "completeness": dataset["completeness"],
        "suggested_questions": datasets_service.suggested_questions(dataset),
    }


@router.delete("/{dataset_id}")
def delete_dataset(dataset_id: int):
    dataset = datasets_db.delete_dataset(dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id} was not found.")
    cache.invalidate(dataset_id)
    cache.invalidate_list()
    storage.delete_file(dataset["storage_path"])
    return {
        "status": "deleted",
        "id": dataset_id,
        "name": dataset["name"],
    }
