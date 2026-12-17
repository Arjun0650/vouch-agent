"""Analysis history endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from backend.database import history as history_db

router = APIRouter(tags=["history"])


@router.get("/history")
def list_history():
    return history_db.list_conversations()


@router.get("/history/{conversation_id}")
def get_conversation(conversation_id: int):
    conversation = history_db.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(
            status_code=404, detail=f"Conversation {conversation_id} was not found."
        )
    return {
        **conversation,
        "messages": history_db.get_messages(conversation_id),
    }


@router.delete("/history/{conversation_id}")
def delete_conversation(conversation_id: int):
    if not history_db.delete_conversation(conversation_id):
        raise HTTPException(
            status_code=404, detail=f"Conversation {conversation_id} was not found."
        )
    return {"status": "deleted", "id": conversation_id}
