"""Conversation and message persistence for the AI Assistant."""

import json
from typing import Any, Dict, List, Optional

import db


def create_conversation(
    dataset_id: Optional[int],
    dataset_name: Optional[str],
    title: str,
    business_id: str = "vouch-ai-business",
) -> int:
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO conversations (dataset_id, dataset_name, title, business_id)
            VALUES (?, ?, ?, ?)
            """,
            (dataset_id, dataset_name, title[:200], business_id),
        )
        return int(cur.lastrowid)


def get_conversation(
    conversation_id: int, business_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    with db.get_connection() as conn:
        if business_id is not None:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ? AND business_id = ?",
                (conversation_id, business_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
    return dict(row) if row else None


def touch_conversation(conversation_id: int) -> None:
    with db.get_connection() as conn:
        conn.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conversation_id,),
        )


def add_message(
    conversation_id: int,
    role: str,
    content: str,
    supporting: Optional[Dict[str, Any]] = None,
) -> int:
    with db.get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, supporting_json)
            VALUES (?, ?, ?, ?)
            """,
            (
                conversation_id,
                role,
                content,
                json.dumps(supporting) if supporting is not None else None,
            ),
        )
        conn.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conversation_id,),
        )
        return int(cur.lastrowid)


def add_exchange(
    conversation_id: int,
    user_text: str,
    assistant_text: str,
    supporting: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist both sides of one exchange in a single connection/commit."""
    payload = json.dumps(supporting) if supporting is not None else None
    with db.get_connection() as conn:
        conn.executemany(
            """
            INSERT INTO messages (conversation_id, role, content, supporting_json)
            VALUES (?, ?, ?, ?)
            """,
            [
                (conversation_id, "user", user_text, None),
                (conversation_id, "assistant", assistant_text, payload),
            ],
        )
        conn.execute(
            "UPDATE conversations SET updated_at = datetime('now') WHERE id = ?",
            (conversation_id,),
        )


def list_conversations(limit: int = 100) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.dataset_id, c.dataset_name, c.title,
                   c.created_at, c.updated_at,
                   COUNT(m.id) AS message_count
            FROM conversations c
            LEFT JOIN messages m ON m.conversation_id = c.id
            GROUP BY c.id
            ORDER BY c.updated_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_messages(conversation_id: int) -> List[Dict[str, Any]]:
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, role, content, supporting_json, created_at
            FROM messages WHERE conversation_id = ? ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["supporting"] = (
                json.loads(item.pop("supporting_json"))
                if item.get("supporting_json")
                else None
            )
        except (TypeError, ValueError):
            item["supporting"] = None
            item.pop("supporting_json", None)
        result.append(item)
    return result


def delete_conversation(conversation_id: int) -> bool:
    with db.get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM conversations WHERE id = ?", (conversation_id,)
        )
        return cur.rowcount > 0
