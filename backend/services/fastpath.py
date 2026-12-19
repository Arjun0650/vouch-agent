"""Deterministic answers for SIMPLE questions.

Metadata-only questions never load the CSV; aggregation questions use the
cached DataFrame. No Gemini call and no generated numbers are involved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.services.routing import Route

METADATA_KINDS = {"record_count", "column_count", "column_names", "missing", "duplicates", "distinct"}
_STOPWORDS = {
    "values", "value", "records", "rows", "count", "number", "the", "of", "in",
    "are", "is", "there", "exist", "exists", "does", "how", "many", "present",
    "data", "dataset", "this", "a", "an", "for", "with", "do", "we", "have",
}


@dataclass
class FastAnswer:
    reply: str
    plan: Optional[Dict[str, Any]]
    result: Dict[str, Any]
    supported: bool = True


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def _distinct_column(question: str, dataset: Dict[str, Any]) -> Tuple[Optional[str], List[str]]:
    columns = [str(column.get("name", "")) for column in (dataset.get("columns_json") or [])]
    q = re.sub(r"[^a-z0-9_]+", " ", (question or "").lower())
    match = re.search(r"\b(?:unique|distinct)\s+([a-z0-9_ ]{1,40})", q)
    candidate = ""
    if match:
        candidate = " ".join(
            word for word in match.group(1).split() if word not in _STOPWORDS
        ).strip()
    if candidate.endswith("s") and len(candidate) > 3:
        candidate = candidate[:-1]
    if candidate:
        for name in columns:
            lowered = name.lower()
            if lowered == candidate or candidate in lowered or lowered in candidate:
                return name, columns
        return None, columns
    if len(columns) == 1:
        return columns[0], columns
    return None, columns


def answer(
    question: str,
    route: Route,
    dataset: Dict[str, Any],
    frame: Optional[pd.DataFrame],
) -> Optional[FastAnswer]:
    """Return a grounded answer, or None when a real plan is required."""
    kind = route.kind

    if kind == "record_count":
        count = int(dataset.get("row_count") or 0)
        return FastAnswer(
            f"Your dataset contains {count:,} {_plural(count, 'record', 'records')}.",
            {"operation": "count"},
            {"operation": "count", "record_count": count, "dataset_rows": count},
        )

    if kind == "column_count":
        count = int(dataset.get("column_count") or 0)
        return FastAnswer(
            f"Your dataset contains {count:,} {_plural(count, 'column', 'columns')}.",
            {"operation": "columns"},
            {"operation": "columns", "column_count": count, "record_count": int(dataset.get("row_count") or 0)},
        )

    if kind == "column_names":
        names = [str(column.get("name", "")) for column in (dataset.get("columns_json") or [])]
        shown = ", ".join(names[:25]) + (" …" if len(names) > 25 else "")
        return FastAnswer(
            f"Your dataset has {len(names)} columns: {shown}.",
            {"operation": "columns"},
            {"operation": "columns", "columns": names, "column_count": len(names)},
        )

    if kind == "missing":
        per_column = dataset.get("missing_json") or {}
        total = int(dataset.get("total_missing") or 0)
        affected = [(name, int(value)) for name, value in per_column.items() if value]
        detail = ", ".join(f"{name}: {value}" for name, value in affected[:6])
        reply = (
            "No missing values were found."
            if not total else
            f"Your dataset contains {total:,} missing "
            f"{_plural(total, 'value', 'values')} across {len(affected)} "
            f"{_plural(len(affected), 'column', 'columns')}"
            + (f" — {detail}." if detail else ".")
        )
        return FastAnswer(
            reply,
            {"operation": "missing"},
            {
                "operation": "missing",
                "total_missing": total,
                "rows": [{"column": name, "missing": int(value)} for name, value in per_column.items()],
                "record_count": int(dataset.get("row_count") or 0),
            },
        )

    if kind == "duplicates":
        count = int(dataset.get("duplicate_rows") or 0)
        return FastAnswer(
            f"Your dataset contains {count:,} duplicate {_plural(count, 'row', 'rows')}.",
            {"operation": "duplicates"},
            {
                "operation": "duplicates",
                "duplicate_rows": count,
                "record_count": int(dataset.get("row_count") or 0),
            },
        )

    if kind == "distinct":
        column, available = _distinct_column(question, dataset)
        if column is None:
            detail = f" Available columns: {', '.join(available)}." if available else ""
            return FastAnswer(
                "I couldn't identify which column to count unique values for." + detail,
                None,
                {"operation": "distinct", "columns": available},
                supported=False,
            )
        unique = 0
        for item in dataset.get("columns_json") or []:
            if str(item.get("name", "")) == column:
                unique = int(item.get("unique") or 0)
                break
        return FastAnswer(
            f"Column '{column}' has {unique:,} unique {_plural(unique, 'value', 'values')}.",
            {"operation": "distinct", "value_column": column},
            {
                "operation": "distinct",
                "column": column,
                "distinct_count": unique,
                "record_count": int(dataset.get("row_count") or 0),
            },
        )

    if kind in ("aggregate", "aggregate_range") and frame is not None:
        column = route.detail
        if column not in frame.columns:
            return None
        excluded_missing = int(frame[column].isna().sum())
        series = frame[column].dropna()
        count = int(len(series))
        if series.empty:
            return FastAnswer(
                f"No values were available for '{column}'.",
                {"operation": kind, "value_column": column},
                {"operation": kind, "column": column, "value": None, "record_count": 0},
            )
        if kind == "aggregate_range":
            lowest, highest = float(series.min()), float(series.max())
            return FastAnswer(
                f"The minimum {column} is {lowest:,.2f} and the maximum is "
                f"{highest:,.2f} across {count:,} records.",
                {"operation": "minmax", "value_column": column},
                {
                    "operation": "minmax", "column": column, "min": lowest, "max": highest,
                    "record_count": count, "dataset_rows": int(len(frame)),
                },
            )

        function = route.function or "sum"
        if function == "sum":
            value, label = float(series.sum()), "total"
        elif function == "mean":
            value, label = float(series.mean()), "average"
        elif function == "min":
            value, label = float(series.min()), "minimum"
        elif function == "max":
            value, label = float(series.max()), "maximum"
        else:
            value, label = float(series.sum()), "total"
        note = (
            f" {excluded_missing:,} records with missing '{column}' values were "
            "excluded, not treated as zero." if excluded_missing else ""
        )
        return FastAnswer(
            f"The {label} of {column} is {value:,.2f} across {count:,} records.{note}",
            {"operation": function, "value_column": column},
            {
                "operation": function, "function": function, "column": column,
                "value": value, "record_count": count, "dataset_rows": int(len(frame)),
                "excluded_missing": excluded_missing,
            },
        )

    return None
