"""Gemini response generation with a hard numeric-safety guard."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Tuple

from backend.services.analysis import deterministic_answer
from llm import LLMError, call_llm

logger = logging.getLogger(__name__)

RESPONSE_SYSTEM_PROMPT = """You are a senior business and financial analyst writing for business owners and accountants.
You receive a question and VERIFIED RESULTS computed by Python/Pandas. You do not calculate.

Rules:
- State only facts and figures present in VERIFIED RESULTS. Never compute, estimate or invent a number or percentage.
- If a value is missing, null or unavailable, say so plainly. Never treat missing as zero.
- Use markdown with short sections where useful: **Direct Answer**, **Key Findings** (bullets),
  **Business Explanation**, **Observation**, **Suggested Follow-up**. Use only the sections that add value.
- Simple questions deserve a one-sentence answer. Analytical questions deserve a structured explanation.
- Label facts, observations and suggestions separately. Never present a suggestion as a confirmed conclusion.
- Never claim a cause for a change unless the verified data explicitly supports it. Do not imply causation from correlation.
- Never approve, pay, modify or initiate any financial action. Never claim an action was performed.
- Reference the exact column names and applied filters. Be concise, professional and evidence-based.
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
    context_note: str = "",
) -> Tuple[str, str]:
    """Return (answer text, source). Deterministic fallback is always safe."""
    from backend.services.explanation import build_explanation

    fallback = build_explanation(question, plan, result, dataset)

    # When Pandas already produced a table, the template states those verified
    # rows directly. No LLM call is needed and no number can be invented.
    if result.get("rows") or result.get("trend") or result.get("concentration"):
        return fallback, "template"

    facts = {
        "question": question,
        "dataset": dataset.get("name"),
        "operation": plan["operation"],
        "columns": [plan.get("value_column"), plan.get("group_column"), plan.get("sort_column")],
        "applied_filters": applied_filters,
        "verified_results": result,
        "conversation_context": context_note or "(none)",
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
