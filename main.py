"""FastAPI application for the Vouch AI enterprise dashboard.

The original accounts-payable endpoints are preserved. Dataset management,
analysis history, dataset-grounded chat and the static dashboard UI are added
alongside them.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent
import db
import hindsight_memory
import memory
from backend.auth import AuthContext, get_auth_context, require_permission
from backend.database.schema import init_dashboard_schema
from backend.errors import DatasetNotFoundError
from backend.routes import copilot as copilot_routes
from backend.routes import datasets as datasets_routes
from backend.routes import history as history_routes
from backend.services.assistant import answer_dataset_question_async
from backend.services.cache import cache
from backend.storage import files as storage
from llm import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMInvalidRequestError,
    LLMRateLimitError,
    LLMResponseError,
    LLMServerError,
    LLMTimeoutError,
)

logger = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    init_dashboard_schema()
    yield


app = FastAPI(title="Vouch AI Agent — Enterprise Dashboard", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:8100"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class MemoryCreate(BaseModel):
    vendor_name: str
    text: str


class ChatRequest(BaseModel):
    message: str
    dataset_id: Optional[int] = None
    conversation_id: Optional[int] = None
    use_memory: bool = True
    consent_granted: bool = False


# --------------------------------------------------------------------------- #
# Error handling: no raw tracebacks or credentials reach API clients.
# --------------------------------------------------------------------------- #
@app.exception_handler(LLMError)
async def llm_error_handler(request: Request, exc: LLMError) -> JSONResponse:
    if isinstance(exc, LLMRateLimitError):
        status = 429
    elif isinstance(exc, LLMTimeoutError):
        status = 504
    elif isinstance(exc, (LLMAuthenticationError, LLMConnectionError)):
        status = 502
    elif isinstance(exc, (LLMInvalidRequestError, LLMResponseError, LLMServerError)):
        status = 502
    else:
        status = 500
    logger.error(
        "LLM failure on %s %s: category=%s detail=%s",
        request.method,
        request.url.path,
        getattr(exc, "category", "llm_error"),
        exc,
    )
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(DatasetNotFoundError)
async def not_found_handler(request: Request, exc: DatasetNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(sqlite3.Error)
async def database_error_handler(request: Request, exc: sqlite3.Error) -> JSONResponse:
    logger.exception("Database failure on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=503,
        content={"detail": "The database is temporarily unavailable. Please retry."},
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unexpected error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please try again."},
    )


# --------------------------------------------------------------------------- #
# Health, settings and dashboard metrics (all derived from real backend data)
# --------------------------------------------------------------------------- #
@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "vouch-ai-dashboard",
        "dataset_count": len(cache.dataset_list()),
        "memory_configured": bool(os.getenv("HINDSIGHT_API_KEY", "").strip()),
    }


@app.get("/memories")
def list_memories() -> list:
    """Read-only list of stored memories. Returns [] when unavailable."""
    return hindsight_memory.list_memories()


@app.get("/settings")
def settings() -> dict:
    """Non-sensitive runtime settings for the Settings page."""
    def number(name: str, default: str) -> str:
        return os.getenv(name, default).strip() or default

    return {
        "llm_base_url": number("LLM_BASE_URL", ""),
        "llm_model": number("LLM_MODEL", ""),
        "api_key_configured": bool(os.getenv("LLM_API_KEY", "").strip()),
        "connect_timeout": number("LLM_CONNECT_TIMEOUT", "10"),
        "read_timeout": number("LLM_READ_TIMEOUT", "120"),
        "write_timeout": number("LLM_WRITE_TIMEOUT", "30"),
        "pool_timeout": number("LLM_POOL_TIMEOUT", "10"),
        "max_retries": number("LLM_MAX_RETRIES", "2"),
        "storage_directory": storage.STORAGE_DIR.name,
    }


@app.get("/stats")
def dashboard_stats() -> dict:
    datasets = cache.dataset_list()
    vendors = db.get_vendors()
    bills = db.get_bills()
    total_missing = sum(item["total_missing"] for item in datasets)
    duplicates = sum(item["duplicate_rows"] for item in datasets)
    completeness = (
        round(sum(item["completeness"] for item in datasets) / len(datasets), 2)
        if datasets
        else 100.0
    )
    return {
        "total_datasets": len(datasets),
        "total_records": sum(item["row_count"] for item in datasets),
        "total_columns": sum(item["column_count"] for item in datasets),
        "missing_values": total_missing,
        "duplicate_rows": duplicates,
        "average_completeness": completeness,
        "recent_datasets": datasets[:6],
        "vendor_count": len(vendors),
        "bill_count": len(bills),
    }


# --------------------------------------------------------------------------- #
# Dashboard routers
# --------------------------------------------------------------------------- #
app.include_router(datasets_routes.router)
app.include_router(history_routes.router)
app.include_router(copilot_routes.router)


# --------------------------------------------------------------------------- #
# Preserving original accounts-payable endpoints
# --------------------------------------------------------------------------- #
@app.get("/vendors")
def list_vendors():
    return db.get_vendors()


@app.get("/bills")
def list_bills():
    return db.get_bills()


@app.post("/memory")
def create_memory(payload: MemoryCreate):
    if not payload.text.strip():
        raise HTTPException(status_code=400, detail="Memory text must not be empty.")
    try:
        saved = memory.save_memory(payload.vendor_name, payload.text)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {
        "status": "saved" if saved else "duplicate",
        "vendor_name": payload.vendor_name,
        "text": payload.text.strip(),
        "saved": saved,
    }


@app.get("/memory/{vendor_name}")
def get_vendor_memory(vendor_name: str):
    return {
        "vendor_name": vendor_name,
        "memories": memory.recall_memory(vendor_name),
    }


@app.post("/memory/reset/{vendor_name}")
def reset_vendor_memory(vendor_name: str):
    try:
        deleted = db.clear_memories(vendor_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"status": "reset", "vendor_name": vendor_name, "deleted_count": deleted}


@app.post("/agent/chat")
async def agent_chat(
    payload: ChatRequest,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    if not payload.message.strip():
        raise HTTPException(status_code=400, detail="Message must not be empty.")
    if payload.dataset_id is None:
        # Original invoice / correction / other behaviour, unchanged.
        return agent.handle_chat(payload.message)
    return await answer_dataset_question_async(
        payload.message, payload.dataset_id, payload.conversation_id, payload.use_memory
    )


# --------------------------------------------------------------------------- #
# Static dashboard UI (hash-based routing: no server-side fallback required)
# --------------------------------------------------------------------------- #
if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")
