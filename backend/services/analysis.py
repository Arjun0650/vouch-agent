"""Controlled, dataset-grounded analysis engine.

The LLM may only propose a *plan* that references real columns and a whitelist
of operations. Every number returned to the user is computed here with Pandas
from the uploaded file. There is no eval(), exec() or arbitrary code execution.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.services.datasets import to_json_safe

SUPPORTED = {
    "count",
    "sum",
    "mean",
    "min",
    "max",
    "group_by",
    "filter",
    "sort",
    "duplicates",
    "missing",
    "describe",
    "distinct",
    "columns",
    "period",
    "trend",
    "period_compare",
    "compare",
    "concentration",
    "insights",
}

ALIASES = {
    "total": "sum",
    "average": "mean",
    "avg": "mean",
    "highest": "max",
    "lowest": "min",
    "largest": "max",
    "smallest": "min",
    "top": "sort",
    "list": "filter",
    "show": "filter",
    "group": "group_by",
    "compare": "group_by",
    "distribution": "group_by",
    "breakdown": "group_by",
    "unique": "distinct",
    "schema": "columns",
}

AGGREGATIONS = {"sum", "mean", "min", "max"}
FILTER_OPERATORS = {
    "eq": "==",
    "ne": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "contains": "contains",
    "not_contains": "not_contains",
}


class AnalysisError(ValueError):
    """Raised when a question cannot be answered from this dataset."""


def _match_column(value: Any, columns: List[str]) -> Optional[str]:
    if not isinstance(value, str):
        return None
    target = value.strip().lower()
    for column in columns:
        if column.lower() == target:
            return column
    return None


def _coerce_value(value: Any, column: pd.Series) -> Any:
    if isinstance(value, (int, float, bool)):
        return value
    text = str(value).strip().strip("'\"")
    if pd.api.types.is_numeric_dtype(column):
        try:
            return float(text)
        except ValueError:
            return text
    lowered = text.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    return text


def validate_plan(raw: Any, frame: pd.DataFrame) -> Dict[str, Any]:
    """Strictly validate a proposed plan against the real dataframe schema."""
    if not isinstance(raw, dict):
        raise AnalysisError("The analysis plan was not a valid object.")

    columns = [str(column) for column in frame.columns]
    operation = str(raw.get("operation") or "unknown").strip().lower()
    operation = ALIASES.get(operation, operation)
    if operation not in SUPPORTED:
        raise AnalysisError(
            "I can't answer that with the supported analysis operations. "
            "Try counting, totals, averages, grouping, filtering or missing values."
        )

    def resolve(field: str) -> Optional[str]:
        value = raw.get(field)
        if value in (None, ""):
            return None
        resolved = _match_column(value, columns)
        if resolved is None:
            raise AnalysisError(
                f"'{value}' is not a column in this dataset. "
                f"Available columns: {', '.join(columns)}."
            )
        return resolved

    value_column = resolve("value_column")
    group_column = resolve("group_column")
    sort_column = resolve("sort_column") or resolve("sort")

    if operation in AGGREGATIONS and value_column is None:
        value_column = next(
            (c for c in columns if pd.api.types.is_numeric_dtype(frame[c])), None
        )
    if operation in AGGREGATIONS and value_column is not None:
        if not pd.api.types.is_numeric_dtype(frame[value_column]):
            raise AnalysisError(
                f"'{value_column}' is not numeric, so it cannot be summed or averaged."
            )
    if operation == "group_by":
        if group_column is None:
            group_column = next(
                (
                    c
                    for c in columns
                    if not pd.api.types.is_numeric_dtype(frame[c])
                ),
                columns[0] if columns else None,
            )
        if value_column is None:
            value_column = next(
                (c for c in columns if pd.api.types.is_numeric_dtype(frame[c])), None
            )
    if operation == "sort" and sort_column is None:
        sort_column = value_column or next(
            (c for c in columns if pd.api.types.is_numeric_dtype(frame[c])), None
        )
    if operation == "describe" and value_column is None:
        value_column = next(
            (c for c in columns if pd.api.types.is_numeric_dtype(frame[c])), None
        )
    if operation == "distinct" and value_column is None:
        value_column = group_column or (columns[0] if columns else None)

    filters: List[Dict[str, Any]] = []
    raw_filters = raw.get("filters") or []
    if isinstance(raw_filters, dict):
        raw_filters = [raw_filters]
    if isinstance(raw_filters, list):
        for item in raw_filters:
            if not isinstance(item, dict):
                continue
            column = _match_column(item.get("column"), columns)
            if column is None:
                raise AnalysisError(
                    f"'{item.get('column')}' is not a column in this dataset. "
                    f"Available columns: {', '.join(columns)}."
                )
            operator = str(item.get("operator") or "eq").strip().lower().replace("=", "eq")
            operator = {
                "==": "eq",
                "!=": "ne",
                ">": "gt",
                ">=": "gte",
                "<": "lt",
                "<=": "lte",
            }.get(operator, operator)
            if operator not in FILTER_OPERATORS:
                raise AnalysisError(f"Unsupported filter operator: {operator}.")
            value = _coerce_value(item.get("value"), frame[column])
            if value is None:
                raise AnalysisError("A filter is missing its value.")
            filters.append({"column": column, "operator": operator, "value": value})

    try:
        limit = int(raw.get("limit") or 10)
    except (TypeError, ValueError):
        limit = 10
    limit = max(1, min(limit, 100))

    ascending = bool(raw.get("ascending", False))

    return {
        "operation": operation,
        "value_column": value_column,
        "group_column": group_column,
        "sort_column": sort_column,
        "filters": filters,
        "limit": limit,
        "ascending": ascending,
    }


def apply_filters(frame: pd.DataFrame, filters: List[Dict[str, Any]]) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    work = frame
    applied: List[Dict[str, Any]] = []
    for item in filters:
        column, operator, value = item["column"], item["operator"], item["value"]
        series = work[column]
        symbol = FILTER_OPERATORS[operator]
        try:
            if operator == "contains":
                mask = series.astype(str).str.contains(str(value), case=False, na=False)
            elif operator == "not_contains":
                mask = ~series.astype(str).str.contains(str(value), case=False, na=False)
            elif operator == "eq":
                mask = series == value
            elif operator == "ne":
                mask = series != value
            elif operator == "gt":
                mask = series > value
            elif operator == "gte":
                mask = series >= value
            elif operator == "lt":
                mask = series < value
            else:
                mask = series <= value
        except TypeError as exc:
            raise AnalysisError(
                f"Could not compare '{value}' with column '{column}' ({exc})."
            ) from exc
        work = work[mask]
        applied.append({"column": column, "operator": symbol, "value": to_json_safe(value)})
    return work, applied


def _rows(frame: pd.DataFrame, limit: int) -> List[Dict[str, Any]]:
    return [
        {key: to_json_safe(value) for key, value in row.items()}
        for row in frame.head(limit).to_dict(orient="records")
    ]


def execute_plan(frame: pd.DataFrame, plan: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Run a validated plan and return (verified result, applied filters)."""
    work, applied = apply_filters(frame, plan["filters"])
    operation = plan["operation"]
    limit = plan["limit"]
    result: Dict[str, Any] = {"operation": operation}

    if operation == "count":
        result.update({"record_count": int(len(work))})

    elif operation in AGGREGATIONS:
        column = plan["value_column"]
        series = work[column].dropna()
        value = None if series.empty else series.agg(
            {"sum": "sum", "mean": "mean", "min": "min", "max": "max"}[operation]
        )
        numeric = None if value is None else float(value)
        if numeric is not None and not math.isfinite(numeric):
            numeric = None
        result.update(
            {
                "function": operation,
                "column": column,
                "value": numeric,
                "record_count": int(len(series)),
                "dataset_rows": int(len(work)),
            }
        )

    elif operation == "group_by":
        group_column, value_column = plan["group_column"], plan["value_column"]
        if value_column is None:
            counts = work.groupby(group_column, dropna=False).size()
            counts = counts.sort_values(ascending=False).head(limit)
            rows = [
                {"group": to_json_safe(key), "value": int(value)}
                for key, value in counts.items()
            ]
            function = "count"
        else:
            grouped = (
                work.groupby(group_column, dropna=False)[value_column]
                .agg("sum")
                .sort_values(ascending=False)
                .head(limit)
            )
            rows = [
                {"group": to_json_safe(key), "value": to_json_safe(value)}
                for key, value in grouped.items()
            ]
            function = "sum"
        result.update(
            {
                "group_column": group_column,
                "value_column": value_column,
                "function": function,
                "rows": rows,
                "record_count": int(len(work)),
            }
        )

    elif operation in ("filter", "sort"):
        if operation == "sort" and plan["sort_column"]:
            work = work.sort_values(
                by=plan["sort_column"], ascending=plan["ascending"], na_position="last"
            )
        result.update(
            {
                "rows": _rows(work, limit),
                "record_count": int(len(work)),
                "sort_column": plan["sort_column"],
                "ascending": plan["ascending"],
            }
        )

    elif operation == "duplicates":
        count = int(frame.duplicated().sum())
        samples = _rows(frame[frame.duplicated(keep=False)], limit)
        result.update({"duplicate_rows": count, "rows": samples, "record_count": int(len(frame))})

    elif operation == "missing":
        rows = []
        for column in work.columns:
            missing_count = int(work[column].isna().sum())
            rows.append(
                {
                    "column": str(column),
                    "missing": missing_count,
                    "present": int(len(work)) - missing_count,
                    "missing_pct": round(missing_count / len(work) * 100, 2)
                    if len(work)
                    else 0.0,
                }
            )
        result.update({"rows": rows, "record_count": int(len(work))})

    elif operation == "describe":
        column = plan["value_column"]
        series = work[column].dropna()
        if series.empty:
            summary = {}
        else:
            summary = {
                "count": int(series.count()),
                "mean": float(series.mean()),
                "min": float(series.min()),
                "max": float(series.max()),
                "std": float(series.std()) if len(series) > 1 else 0.0,
            }
        result.update({"column": column, "summary": summary, "record_count": int(len(series))})

    elif operation == "distinct":
        column = plan["value_column"]
        values = work[column].dropna().unique()[:limit]
        result.update(
            {
                "column": column,
                "distinct_count": int(work[column].nunique(dropna=True)),
                "values": [to_json_safe(value) for value in values],
                "record_count": int(len(work)),
            }
        )

    else:  # columns
        result.update(
            {
                "columns": [str(column) for column in frame.columns],
                "column_count": int(len(frame.columns)),
                "record_count": int(len(frame)),
            }
        )

    return result, applied


def deterministic_answer(question: str, plan: Dict[str, Any], result: Dict[str, Any], dataset_name: str) -> str:
    """Grounded fallback wording, using only numbers produced by Pandas."""
    operation = plan["operation"]
    dataset_rows = result.get("dataset_rows", result.get("record_count", 0))
    base = f"Based on {dataset_rows:,} records from {dataset_name}:"

    if operation == "count":
        return f"There are {result['record_count']:,} records in {dataset_name}."
    if operation in AGGREGATIONS:
        value = result["value"]
        label = {"sum": "total", "mean": "average", "min": "minimum", "max": "maximum"}[operation]
        if value is None:
            return f"No values were available to calculate the {label} of {result['column']}."
        return (
            f"The {label} of {result['column']} is {value:,.2f} "
            f"across {result['record_count']:,} matching records."
        )
    if operation == "group_by":
        rows = result["rows"]
        if not rows:
            return "No matching records were found for that grouping."
        top = rows[0]
        return (
            f"{result['group_column']} '{top['group']}' leads with {top['value']}. "
            f"{len(rows)} group(s) shown from {result['record_count']:,} records."
        )
    if operation == "duplicates":
        return (
            f"{result['duplicate_rows']:,} duplicate rows were found in "
            f"{result['record_count']:,} records."
        )
    if operation == "missing":
        affected = [row for row in result["rows"] if row["missing"] > 0]
        if not affected:
            return "No missing values were found in any column."
        detail = "; ".join(f"{row['column']}: {row['missing']}" for row in affected[:5])
        return f"Missing values were found in {len(affected)} column(s) — {detail}."
    if operation == "describe":
        summary = result["summary"]
        if not summary:
            return f"No values were available for {result['column']}."
        return (
            f"{result['column']}: count {summary['count']:,}, mean {summary['mean']:,.2f}, "
            f"minimum {summary['min']:,.2f}, maximum {summary['max']:,.2f}."
        )
    if operation == "distinct":
        return (
            f"{result['column']} has {result['distinct_count']:,} distinct values "
            f"across {result['record_count']:,} records."
        )
    if operation == "columns":
        return f"This dataset has {result['column_count']} columns: {', '.join(result['columns'])}."
    if operation in ("filter", "sort"):
        return f"{len(result['rows'])} row(s) shown from {result['record_count']:,} matching records."
    return f"{base} I could not produce a verified result for that question."


def question_to_plan(question: str, frame: pd.DataFrame) -> Dict[str, Any]:
    """Deterministic fallback planner used when Gemini is unavailable."""
    q = (question or "").lower()
    columns = [str(column) for column in frame.columns]
    numeric = [c for c in columns if pd.api.types.is_numeric_dtype(frame[c])]
    categorical = [c for c in columns if not pd.api.types.is_numeric_dtype(frame[c])]

    def mentioned(pool: List[str]) -> Optional[str]:
        return next((c for c in pool if c.lower() in q), None)

    raw: Dict[str, Any] = {"operation": "unknown", "filters": [], "limit": 10}

    if "column" in q and any(word in q for word in ("list", "what", "which", "show")) and not mentioned(columns):
        raw["operation"] = "columns"
    elif "duplicate" in q:
        raw["operation"] = "duplicates"
    elif any(word in q for word in ("missing", "null", "blank", "empty")):
        raw["operation"] = "missing"
    elif "distinct" in q or "unique" in q:
        raw["operation"] = "distinct"
        raw["value_column"] = mentioned(columns) or numeric[0] if columns else None
    elif "how many" in q or "number of records" in q or "row count" in q or q.strip().startswith("count "):
        if mentioned(numeric) or mentioned(categorical):
            raw["operation"] = "filter"
        else:
            raw["operation"] = "count"
    else:
        agg = None
        if re.search(r"\b(total|sum|calculate)\b", q):
            agg = "sum"
        elif re.search(r"\b(average|mean|avg)\b", q):
            agg = "mean"
        elif re.search(r"\b(minimum|lowest|min|smallest)\b", q):
            agg = "min"
        elif re.search(r"\b(maximum|highest|max|largest)\b", q):
            agg = "max"

        group_col = mentioned(categorical)
        compare = any(word in q for word in ("which", "compare", "by ", "per ", "group", "breakdown"))
        if compare and group_col and categorical:
            raw["operation"] = "group_by"
            raw["group_column"] = group_col
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif any(word in q for word in ("sort", "order", "top ", "rank")):
            raw["operation"] = "sort"
            raw["sort_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
            raw["ascending"] = any(word in q for word in ("lowest", "ascending", "smallest"))
        elif agg:
            raw["operation"] = agg
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif mentioned(columns):
            raw["operation"] = "filter"
        elif "column" in q:
            raw["operation"] = "columns"

    # Parse explicit filters such as "amount > 100" or "category = 'Food'".
    for column in columns:
        pattern = rf"\b{re.escape(column.lower())}\s*(>=|<=|==|=|>|<)\s*([^\s,]+)"
        match = re.search(pattern, q)
        if match:
            raw["filters"].append(
                {"column": column, "operator": match.group(1), "value": match.group(2)}
            )

    top_match = re.search(r"\btop\s+(\d+)", q)
    if top_match:
        raw["limit"] = max(1, min(int(top_match.group(1)), 100))
    return raw
