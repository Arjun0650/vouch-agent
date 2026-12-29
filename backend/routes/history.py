"""Analysis history endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.auth import AuthContext, require_permission
from backend.database import history as history_db

router = APIRouter(tags=["history"])


@router.get("/history")
def list_history(ctx: AuthContext = Depends(require_permission("ai:read"))):
    return history_db.list_conversations()


@router.get("/history/{conversation_id}")
def get_conversation(
    conversation_id: int,
    ctx: AuthContext = Depends(require_permission("ai:read")),
):
    conversation = history_db.get_conversation(conversation_id, business_id=ctx.business_id)
    if conversation is None:
        raise HTTPException(
            status_code=404, detail=f"Conversation {conversation_id} was not found."
        )
    return {
        **conversation,
        "messages": history_db.get_messages(conversation_id),
    }


@router.delete("/history/{conversation_id}")
def delete_conversation(
    conversation_id: int,
    ctx: AuthContext = Depends(require_permission("ai:chat")),
):
    existing = history_db.get_conversation(conversation_id, business_id=ctx.business_id)
    if existing is None or not history_db.delete_conversation(conversation_id):
        raise HTTPException(
            status_code=404, detail=f"Conversation {conversation_id} was not found."
        )
    return {"status": "deleted", "id": conversation_id}
