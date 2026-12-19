"""Deterministic professional explanations and contextual follow-up questions.

All language here is templated around verified Pandas results. It never
calculates a figure itself and never asserts a cause it cannot support.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from backend.services import analysis
from backend.services.financial import (
    currency_info,
    format_money,
    format_percent,
    invalid_date_note,
    missing_value_note,
)


def _value(value: Any, currency: Dict[str, Any]) -> str:
    if value is None:
        return "not available"
    if isinstance(value, (int, float)):
        return format_money(value, currency)
    return str(value)


def _date_column(dataset: Dict[str, Any]) -> Optional[str]:
    for column in dataset.get("columns_json") or []:
        name = str(column.get("name", ""))
        if str(column.get("dtype")) == "date" or any(
            hint in name.lower() for hint in ("date", "month", "year", "time", "period")
        ):
            return name
    return None


def follow_up_questions(
    question: str,
    plan: Optional[Dict[str, Any]],
    result: Dict[str, Any],
    dataset: Dict[str, Any],
) -> List[str]:
    """Suggest only next steps supported by columns and values actually seen."""
    operation = result.get("operation")
    group_column = (plan or {}).get("group_column") or result.get("group_column")
    value_column = (plan or {}).get("value_column") or result.get("value_column")
    date_column = (plan or {}).get("date_column") or result.get("date_column") or _date_column(dataset)
    rows = result.get("rows") or []
    questions: List[str] = []

    if operation in ("group_by", "concentration", "compare") and rows:
        top = rows[0].get("group")
        if top is not None and group_column:
            questions.append(f"Show transactions for {top} in {group_column}.")
        if len(rows) >= 2 and group_column:
            questions.append(f"Compare {rows[0].get('group')} with {rows[1].get('group')}.")
        if value_column:
            questions.append(f"What is the average {value_column} by {group_column}?")
        if value_column and date_column:
            questions.append(f"Show the monthly trend for {value_column}.")

    if operation in ("period", "trend", "period_compare"):
        if group_column:
            questions.append(f"Which {group_column} contributed most in the latest period?")
        if value_column:
            questions.append(f"What is the overall total {value_column}?")

    if operation == "insights":
        if group_column and value_column:
            questions.append(f"Which {group_column} accounts for most of the {value_column}?")
        questions.append("Identify missing values in this dataset.")

    if operation in ("sum", "mean", "min", "max") and value_column:
        if group_column:
            questions.append(f"Break down {value_column} by {group_column}.")
        if date_column:
            questions.append(f"Show the monthly trend for {value_column}.")

    if not questions:
        questions = [
            "How many records are present?",
            "Identify missing values.",
        ]
    return questions[:4]


def build_explanation(
    question: str,
    plan: Optional[Dict[str, Any]],
    result: Dict[str, Any],
    dataset: Dict[str, Any],
    context_used: Optional[List[str]] = None,
    follow_ups: Optional[List[str]] = None,
) -> str:
    """Build a structured, business-oriented explanation from verified data."""
    currency = currency_info(dataset)
    operation = result.get("operation", "unknown")
    sections: List[str] = []

    if operation in ("period", "trend", "period_compare", "insights", "compare", "concentration"):
        # The controlled engine already produces structured business wording.
        return analysis.deterministic_answer(
            question, plan or {}, result, dataset.get("name", "the dataset"), currency
        )

    value_column = result.get("value_column") or result.get("column")
    rows = result.get("rows") or []
    filters = result.get("applied_filters") or []

    if operation == "count":
        direct = f"**Direct Answer:** The selection contains {result.get('record_count', 0):,} records."
    elif operation in analysis.AGGREGATIONS:
        label = {"sum": "total", "mean": "average", "min": "minimum", "max": "maximum"}[operation]
        direct = (
            f"**Direct Answer:** The {label} of '{value_column}' is "
            f"{_value(result.get('value'), currency)}."
        )
    elif operation == "group_by":
        top = rows[0] if rows else None
        direct = (
            f"**Direct Answer:** '{top['group']}' leads '{result.get('group_column')}' "
            f"with {_value(top['value'], currency)}."
            if top else "**Direct Answer:** No groups were available."
        )
    elif operation in ("filter", "sort"):
        direct = f"**Direct Answer:** {len(rows)} matching records are shown."
    elif operation == "missing":
        affected = [row for row in rows if row.get("missing")]
        direct = f"**Direct Answer:** Missing values were found in {len(affected)} column(s)."
    elif operation == "distinct":
        direct = (
            f"**Direct Answer:** '{value_column}' has "
            f"{result.get('distinct_count', 0):,} distinct values."
        )
    elif operation == "columns":
        direct = f"**Direct Answer:** The dataset has {result.get('column_count', 0)} columns."
    elif operation == "duplicates":
        direct = f"**Direct Answer:** {result.get('duplicate_rows', 0):,} duplicate rows were found."
    else:
        direct = "**Direct Answer:** I could not produce a verified result for that question."

    sections.append(direct)

    findings: List[str] = []
    if operation == "group_by" and rows:
        total = sum(row["value"] for row in rows if isinstance(row.get("value"), (int, float)))
        for row in rows[:5]:
            share = (
                f" ({row['value'] / total * 100:.2f}% of shown groups)" if total else ""
            )
            findings.append(f"- {row['group']}: {_value(row['value'], currency)}{share}")
    elif operation in ("filter", "sort") and rows:
        for row in rows[:3]:
            label = ", ".join(f"{key}={value}" for key, value in list(row.items())[:3])
            findings.append(f"- {label}")
    elif operation == "missing" and rows:
        for row in [r for r in rows if r.get("missing")][:5]:
            findings.append(f"- {row['column']}: {row['missing']:,} missing")
    elif operation == "distinct" and rows:
        for value in rows[:5]:
            findings.append(f"- {value}")
    if findings:
        sections.append("**Key Findings**\n" + "\n".join(findings))

    parts = []
    if value_column:
        parts.append(f"the '{value_column}' field")
    if result.get("group_column"):
        parts.append(f"grouped by '{result['group_column']}'")
    if filters:
        parts.append("applied filters " + ", ".join(
            f"{f['column']} {f['operator']} {f['value']}" for f in filters
        ))
    explanation = (
        f"Calculated from {result.get('record_count', dataset.get('row_count', 0)):,} "
        f"verified records using " + " and ".join(parts or ["the loaded dataset"]) + "."
    )
    sections.append(f"**Business Explanation**\n{explanation}")

    observations: List[str] = []
    note = missing_value_note(result)
    if note:
        observations.append(note)
    date_note = invalid_date_note(result)
    if date_note:
        observations.append(date_note)
    if currency.get("mixed"):
        observations.append(
            "The data appears to contain more than one currency marker; no conversion was applied."
        )
    if context_used:
        observations.append("Context used: " + "; ".join(context_used))
    if observations:
        sections.append("**Observation**\n" + " ".join(observations))

    if follow_ups:
        sections.append(
            "**Suggested Follow-up**\n" + "\n".join(f"- {question}" for question in follow_ups)
        )
    return "\n\n".join(sections)
