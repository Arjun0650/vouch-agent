"""Fast, bounded conversational replies.

Small talk uses a lightweight model with a short prompt and a hard timeout;
a fixed Vouch AI reply is used if the model is unavailable or slow.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Tuple

from llm import LLMError, call_fast_llm

logger = logging.getLogger(__name__)

SYSTEM = "You are Vouch AI, a friendly business copilot. Reply in one short sentence."

_FALLBACK = "Hi! I am Vouch AI. Ask me about your vendors, bills, or this dataset."


def _prompt(message: str, recent: List[Dict[str, Any]], dataset_name: str) -> str:
    lines = []
    for item in (recent or [])[-3:]:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "")[:160]
        lines.append(f"{role}: {content}")
    lines.append(f"user: {str(message)[:160]}")
    return "\n".join(lines)


def generate_reply(
    message: str,
    recent: List[Dict[str, Any]],
    dataset_name: str,
    topic: str = "chat",
) -> Tuple[str, str]:
    """Return (reply, source) where source is gemini | fixed."""
    try:
        reply = call_fast_llm(SYSTEM, _prompt(message, recent, dataset_name)).strip()
        if reply and len(reply) <= 320:
            return reply, "gemini"
        logger.warning("Chitchat reply was empty or too long; using fixed reply.")
    except LLMError as exc:
        logger.warning("Chitchat LLM unavailable (%s); using fixed reply.", exc.category)
    except Exception as exc:
        logger.warning("Chitchat LLM failed (%s); using fixed reply.", type(exc).__name__)
    return _fallback(topic), "fixed"


def _fallback(topic: str) -> str:
    if topic == "help":
        from backend.services.intent import help_text

        return help_text()
    if topic == "overview":
        return "I can describe the attached dataset and its columns. Ask me about totals, groups or missing values."
    return _FALLBACK
