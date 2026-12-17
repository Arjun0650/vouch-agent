"""Question routing: SIMPLE / MODERATE / COMPLEX.

Routing uses cached dataset metadata only — no LLM call and no CSV load.
SIMPLE questions are answered locally; MODERATE questions use a local parser
and Pandas; COMPLEX questions are the only ones that reach Gemini.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

SIMPLE = "simple"
MODERATE = "moderate"
COMPLEX = "complex"

AGG_WORDS = {
    "total": "sum", "sum": "sum",
    "average": "mean", "avg": "mean", "mean": "mean",
    "minimum": "min", "min": "min", "lowest": "min", "smallest": "min",
    "maximum": "max", "max": "max", "highest": "max", "largest": "max",
}
GENERIC_NUMERIC_WORDS = {"amount", "value", "price", "cost", "number"}


@dataclass(frozen=True)
class Route:
    tier: str
    kind: str
    detail: str = ""
    function: str = ""


def _columns(dataset: Dict[str, Any]) -> List[tuple]:
    return [
        (str(column.get("name", "")), str(column.get("dtype", "text")))
        for column in (dataset.get("columns_json") or [])
    ]


def mentioned_column(question: str, dataset: Dict[str, Any]) -> Optional[str]:
    """Return a real column explicitly named in the question, if any."""
    q = re.sub(r"[^a-z0-9_]+", " ", (question or "").lower())
    for name, _ in _columns(dataset):
        if name and re.search(rf"\b{re.escape(name.lower())}\b", q):
            return name
    return None


def classify(question: str, dataset: Dict[str, Any]) -> Route:
    raw = question or ""
    q = re.sub(r"[^a-z0-9_]+", " ", raw.lower()).strip()
    columns = _columns(dataset)
    names = [name for name, _ in columns]
    numeric = [name for name, dtype in columns if dtype == "numeric"]
    categorical = [name for name, dtype in columns if dtype != "numeric"]

    # Comparisons, filters and sorting always need the controlled local plan.
    if re.search(r"\b(where|having|filter|greater than|less than|at least|at most|between)\b", q) \
            or any(operator in raw for operator in (">", "<", "=", "!=")):
        return Route(MODERATE, "local_plan", "filter")
    if re.search(r"\b(sort|sorted|order|top|rank|arrange|ascending|descending)\b", q):
        return Route(MODERATE, "local_plan", "sort")
    # A categorical field named in a "which/compare/by" question is a grouping.
    if re.search(r"\b(group|grouped|breakdown|compare|comparison|per|each|which)\b", q) \
            and any(re.search(rf"\b{re.escape(name.lower())}\b", q) for name in categorical):
        return Route(MODERATE, "local_plan", "group_by")

    # Metadata-only answers — no CSV load and no Gemini.
    if re.search(r"\b(column names|list\s+(the\s+)?columns|what\s+(are\s+)?(the\s+)?columns|which columns|show columns|schema)\b", q):
        return Route(SIMPLE, "column_names")
    if re.search(r"\b(how many columns|number of columns|column count|count columns)\b", q):
        return Route(SIMPLE, "column_count")
    if re.search(r"\b(how many records|how many rows|number of records|number of rows|row count|record count|count records|count rows|how many entries|how many observations|how many data points)\b", q):
        return Route(SIMPLE, "record_count")
    if re.search(r"\b(missing|null|blank|empty)\b", q) and re.search(r"\b(value|values|count|how many|number)\b", q):
        return Route(SIMPLE, "missing")
    if re.search(r"\bduplicates?\b", q):
        return Route(SIMPLE, "duplicates")
    if re.search(r"\b(unique|distinct)\b", q):
        return Route(SIMPLE, "distinct")

    # Aggregations: only fast-path when a real numeric column is unambiguous.
    aggregations = {
        canonical for word, canonical in AGG_WORDS.items()
        if re.search(rf"\b{word}\b", q)
    }
    if aggregations:
        column = mentioned_column(q, dataset)
        if column is None:
            tokens = set(q.split())
            if len(numeric) == 1 and tokens & GENERIC_NUMERIC_WORDS:
                column = numeric[0]
        if column and column in numeric:
            kind = "aggregate_range" if len(aggregations) > 1 else "aggregate"
            function = next(iter(aggregations)) if len(aggregations) == 1 else ""
            return Route(SIMPLE, kind, column, function)
        return Route(COMPLEX, "gemini", "aggregate_unresolved")

    # Everything else: try the local parser first, escalate to Gemini only if
    # the local plan is not confident (handled in the orchestrator).
    return Route(MODERATE, "local_plan", "default")
