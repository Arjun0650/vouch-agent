"""Gemini question understanding -> validated, structured analysis plan."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Tuple

import pandas as pd

from backend.services.analysis import (
    AnalysisError,
    question_to_plan,
    validate_plan,
)
from llm import LLMError, call_llm

logger = logging.getLogger(__name__)


class PlanUnavailableError(Exception):
    """The model could not produce a usable analysis plan after a retry."""

PLAN_SYSTEM_PROMPT = """You are the query planner for an enterprise data analysis product.
Convert the user's question into a STRICT JSON analysis plan. Do not compute any numbers.
Do not include commentary, markdown or prose. Output only a JSON object.

Supported operations: count, sum, mean, min, max, group_by, filter, sort,
duplicates, missing, describe, distinct, columns, period, trend,
period_compare, compare, concentration, insights.

Business operations:
- period/trend: group numeric values by a DATE column ("granularity": day|week|month|quarter|year).
- period_compare: compare the current month/quarter/year with the previous one.
- compare: compare specific group values listed in "group_values".
- concentration: show the largest groups and their share of the total.
- insights: review concentration, trend, outliers and data quality together.

Schema:
{
  "operation": "one of the supported operations",
  "value_column": "exact column name or null",
  "group_column": "exact column name or null",
  "sort_column": "exact column name or null",
  "ascending": true/false,
  "limit": integer between 1 and 100,
  "filters": [{"column": "exact column name", "operator": "eq|ne|gt|gte|lt|lte|contains", "value": "value"}],
  "date_column": "exact column name or null",
  "granularity": "day|week|month|quarter|year",
  "group_values": ["exact values from the column"],
  "reason": "one short sentence"
}

Rules:
- Use ONLY column names from the provided schema, spelled exactly. Never invent a column.
- "total"/"calculate" -> sum; "average" -> mean; "highest"/"max" -> max; "lowest" -> min.
- "which X has the highest/lowest", "compare", "breakdown by" -> group_by with group_column.
- "find duplicate records" -> duplicates; "missing/null/blank" -> missing.
- "how many records" -> count; "list columns" -> columns.
- "show rows where ..." -> filter with filters; "sort/top N" -> sort with sort_column and limit.
- If the question asks for information not present in the schema, set operation to "unknown".
- Filters must reference real columns. Use null for unknown fields.
- For follow-up questions, honour the provided conversation context: reuse its filters
  and resolve references to the values it supplies. Never guess a value that is absent.
- You are a planner only. Do not calculate or state any numeric result.
"""


def _parse_json(raw: str) -> Dict[str, Any] | None:
    cleaned = (raw or "").strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if match:
        cleaned = match.group(1).strip()
    try:
        data = json.loads(cleaned)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _dataset_context(dataset: Dict[str, Any]) -> str:
    # Only the schema is needed to build a plan. Do not resend the full profile
    # or sample values: columns, types and the verified result are enough.
    columns = (dataset.get("columns_json") or [])[:30]
    lines = [
        f"Dataset: {dataset.get('name')}",
        f"Columns: {dataset.get('column_count')}",
        "Schema (name | type):",
    ]
    for column in columns:
        lines.append(f"- {column.get('name')} | {column.get('dtype')}")
    return "\n".join(lines)


def build_plan(
    question: str,
    dataset: Dict[str, Any],
    frame: pd.DataFrame,
    context_note: str = "",
) -> Tuple[Dict[str, Any], str]:
    """Return (validated plan, source). Falls back safely when Gemini fails."""
    prompt = (
        f"{_dataset_context(dataset)}\n\n"
        f"Conversation context: {context_note or '(none)'}\n\n"
        f"User question: {question}\n\n"
        "Return only the JSON analysis plan."
    )
    try:
        raw = call_llm(PLAN_SYSTEM_PROMPT, prompt, operation="analysis_plan")
    except LLMError as exc:
        logger.warning("Planner LLM unavailable (%s); using deterministic planner.", exc.category)
        return _fallback(question, frame), "fallback"

    parsed = _parse_json(raw)
    if parsed is None:
        # One bounded retry for malformed or missing JSON.
        try:
            raw = call_llm(
                PLAN_SYSTEM_PROMPT,
                prompt + "\nYour previous reply was not valid JSON. Return only the JSON plan.",
                operation="analysis_plan_retry",
            )
            parsed = _parse_json(raw)
        except LLMError as exc:
            logger.warning("Planner retry unavailable (%s); using deterministic planner.", exc.category)
            return _fallback(question, frame), "fallback"
    if parsed is None:
        raise PlanUnavailableError("The analysis plan could not be produced.")

    # A structurally valid plan that references a non-existent column is a
    # real answer ("that field is not in this dataset"), not a transient error.
    return validate_plan(parsed, frame), "gemini"


def _fallback(question: str, frame: pd.DataFrame) -> Dict[str, Any]:
    raw = question_to_plan(question, frame)
    return validate_plan(raw, frame)
