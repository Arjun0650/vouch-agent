"""Gemini response generation with a hard numeric-safety guard."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Tuple

from backend.services.analysis import deterministic_answer
from llm import LLMError, call_llm

logger = logging.getLogger(__name__)

RESPONSE_SYSTEM_PROMPT = """You write concise explanations for an enterprise analytics dashboard.
You will receive a user question, dataset metadata and VERIFIED RESULTS computed by Pandas.

Rules:
- State only facts and numbers present in the VERIFIED RESULTS. Never compute, estimate or invent a number.
- If a value is missing or null, say it was not available.
- Never approve or pay invoices. Never claim an action was performed.
- Mention the relevant column names and any applied filters.
- Write 2 to 4 short sentences in plain business language. No markdown.
"""

_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set:
    values = set()
    for token in _NUMBER.findall(text):
        try:
            values.add(round(float(token.replace(",", "")), 2))
        except ValueError:
            continue
    return values


def _verified_numbers(result: Dict[str, Any], plan: Dict[str, Any]) -> set:
    allowed = _numbers(json.dumps(result, default=str))
    allowed |= _numbers(json.dumps(plan, default=str))
    return allowed


def reply_is_grounded(reply: str, result: Dict[str, Any], plan: Dict[str, Any]) -> bool:
    """Reject a reply containing any number not derived from verified results."""
    reply_numbers = _numbers(reply)
    return not (reply_numbers - _verified_numbers(result, plan))


def generate_answer(
    question: str,
    dataset: Dict[str, Any],
    plan: Dict[str, Any],
    result: Dict[str, Any],
    applied_filters: List[Dict[str, Any]],
) -> Tuple[str, str]:
    """Return (answer text, source). Deterministic fallback is always safe."""
    fallback = deterministic_answer(question, plan, result, dataset.get("name", "the dataset"))
    facts = {
        "question": question,
        "dataset": dataset.get("name"),
        "operation": plan["operation"],
        "columns": [plan.get("value_column"), plan.get("group_column"), plan.get("sort_column")],
        "applied_filters": applied_filters,
        "verified_results": result,
    }
    try:
        reply = call_llm(
            RESPONSE_SYSTEM_PROMPT,
            json.dumps(facts, default=str),
            operation="analysis_reply",
        ).strip()
    except LLMError as exc:
        logger.warning("Response LLM unavailable (%s); using verified fallback.", exc.category)
        return fallback, "fallback"

    if not reply:
        return fallback, "fallback"
    if not reply_is_grounded(reply, result, plan):
        logger.warning("Response LLM introduced numbers outside verified results; using fallback.")
        return fallback, "fallback"
    return reply, "gemini"
