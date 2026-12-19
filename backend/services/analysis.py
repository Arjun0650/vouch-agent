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
from backend.services.financial import format_money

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


def find_date_column(frame: pd.DataFrame) -> Optional[str]:
    """Find a usable date column by value content, then by name hint."""
    hints = ("date", "time", "month", "year", "period", "posted", "created")
    for column in frame.columns:
        lowered = str(column).lower()
        if any(hint in lowered for hint in hints):
            parsed = pd.to_datetime(frame[column], errors="coerce", format="mixed")
            if parsed.notna().mean() >= 0.6:
                return str(column)
    for column in frame.columns:
        parsed = pd.to_datetime(frame[column], errors="coerce", format="mixed")
        if parsed.notna().mean() >= 0.9 and frame[column].nunique() > 3:
            return str(column)
    return None


def validate_plan(
    raw: Any,
    frame: pd.DataFrame,
    extra_filters: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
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
    date_column = resolve("date_column") or resolve("date")

    if operation in ("period", "trend", "period_compare") and date_column is None:
        date_column = find_date_column(frame)
    if operation in ("compare", "concentration", "insights") and group_column is None:
        group_column = next(
            (c for c in columns if not pd.api.types.is_numeric_dtype(frame[c])),
            columns[0] if columns else None,
        )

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

    granularity = str(raw.get("granularity") or "month").strip().lower()
    if granularity not in {"day", "week", "month", "quarter", "year"}:
        granularity = "month"

    def clean_values(value: Any) -> List[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            value = [value]
        return [item for item in value if item is not None and str(item).strip() != ""]

    group_values = clean_values(raw.get("group_values") or raw.get("compare_values"))

    filters: List[Dict[str, Any]] = []
    raw_filters = raw.get("filters") or []
    if isinstance(raw_filters, dict):
        raw_filters = [raw_filters]
    if not isinstance(raw_filters, list):
        raw_filters = []

    def parse_filter(item: Any) -> Dict[str, Any]:
        if not isinstance(item, dict):
            raise AnalysisError("A filter must be an object.")
        column = _match_column(item.get("column"), columns)
        if column is None:
            raise AnalysisError(
                f"'{item.get('column')}' is not a column in this dataset. "
                f"Available columns: {', '.join(columns)}."
            )
        operator = str(item.get("operator") or "eq").strip().lower().replace("=", "eq")
        operator = {
            "==": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte",
        }.get(operator, operator)
        if operator not in FILTER_OPERATORS:
            raise AnalysisError(f"Unsupported filter operator: {operator}.")
        value = _coerce_value(item.get("value"), frame[column])
        if value is None:
            raise AnalysisError("A filter is missing its value.")
        return {"column": column, "operator": operator, "value": value}

    filters = [parse_filter(item) for item in raw_filters]
    if extra_filters:
        filters.extend(parse_filter(item) for item in extra_filters)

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
        "date_column": date_column,
        "granularity": granularity,
        "group_values": group_values,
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


_PERIOD_FREQ = {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}


def _period_result(frame: pd.DataFrame, plan: Dict[str, Any], work: pd.DataFrame, operation: str) -> Dict[str, Any]:
    date_column = plan["date_column"]
    if not date_column:
        raise AnalysisError("No date column is available for a period analysis.")
    parsed = pd.to_datetime(work[date_column], errors="coerce", format="mixed")
    if parsed.isna().all():
        raise AnalysisError(f"Dates in '{date_column}' could not be parsed.")
    valid = work[parsed.notna()].copy()
    periods = parsed[parsed.notna()].dt.to_period(_PERIOD_FREQ[plan["granularity"]]).astype(str)
    valid["__period"] = periods.values
    value_column = plan.get("value_column")
    if value_column:
        grouped = valid.groupby("__period", sort=True)[value_column].sum()
        excluded_missing = int(valid[value_column].isna().sum())
    else:
        grouped = valid.groupby("__period", sort=True).size()
        excluded_missing = 0

    rows = []
    previous = None
    for key, value in grouped.items():
        numeric = float(value) if pd.notna(value) else None
        change = change_pct = None
        if previous is not None and numeric is not None and previous != 0:
            change = numeric - previous
            change_pct = change / abs(previous) * 100
        rows.append(
            {"period": str(key), "value": numeric, "change": change, "change_pct": change_pct}
        )
        if numeric is not None:
            previous = numeric
    return {
        "operation": operation,
        "rows": rows,
        "date_column": date_column,
        "value_column": value_column,
        "granularity": plan["granularity"],
        "record_count": int(len(valid)),
        "excluded_dates": int(parsed.isna().sum()),
        "excluded_missing": excluded_missing,
        "total": float(grouped.sum()),
    }


def _period_compare_result(frame: pd.DataFrame, plan: Dict[str, Any], work: pd.DataFrame) -> Dict[str, Any]:
    date_column = plan["date_column"]
    if not date_column:
        raise AnalysisError("No date column is available for a period comparison.")
    parsed = pd.to_datetime(work[date_column], errors="coerce", format="mixed")
    if parsed.isna().all():
        raise AnalysisError(f"Dates in '{date_column}' could not be parsed.")
    anchor = parsed.max()
    freq = _PERIOD_FREQ[plan["granularity"]]
    current_period = anchor.to_period(freq)
    previous_period = current_period - 1
    period_labels = parsed.dt.to_period(freq)
    current_mask = period_labels == current_period
    previous_mask = period_labels == previous_period
    value_column = plan.get("value_column")
    if value_column:
        current = float(work.loc[current_mask, value_column].dropna().sum())
        previous_available = bool(previous_mask.any())
        previous = (
            float(work.loc[previous_mask, value_column].dropna().sum())
            if previous_available else None
        )
        excluded_missing = int(work.loc[current_mask, value_column].isna().sum())
    else:
        current = float(current_mask.sum())
        previous_available = bool(previous_mask.any())
        previous = float(previous_mask.sum()) if previous_available else None
        excluded_missing = 0
    change = None if previous is None else current - previous
    change_pct = (
        None if previous in (None, 0) else change / abs(previous) * 100
    )
    return {
        "operation": "period_compare",
        "rows": [
            {"period": str(current_period), "label": "current", "value": current},
            {"period": str(previous_period), "label": "previous", "value": previous},
        ],
        "date_column": date_column,
        "value_column": value_column,
        "granularity": plan["granularity"],
        "current": current,
        "previous": previous,
        "change": change,
        "change_pct": change_pct,
        "previous_available": previous_available,
        "record_count": int(current_mask.sum()),
        "excluded_dates": int(parsed.isna().sum()),
        "excluded_missing": excluded_missing,
    }


def _grouped_values(work: pd.DataFrame, group_column: str, value_column: Optional[str]) -> pd.Series:
    if value_column:
        return work.groupby(group_column, dropna=False)[value_column].sum()
    return work.groupby(group_column, dropna=False).size()


def _compare_result(work: pd.DataFrame, plan: Dict[str, Any]) -> Dict[str, Any]:
    group_column = plan["group_column"]
    value_column = plan.get("value_column")
    requested = plan.get("group_values") or []
    if not requested:
        raise AnalysisError("I need the names of the items to compare.")
    present = [value for value in requested if work[group_column].isin([value]).any()]
    if not present:
        raise AnalysisError(
            f"None of the requested values appear in '{group_column}'."
        )
    subset = work[work[group_column].isin(present)]
    grouped = _grouped_values(subset, group_column, value_column)
    total = float(grouped.sum())
    rows = []
    for value in present:
        numeric = float(grouped.get(value, 0)) if value_column else int(grouped.get(value, 0))
        share = numeric / total * 100 if total else None
        rows.append({"group": to_json_safe(value), "value": numeric, "share_pct": share})
    return {
        "operation": "compare",
        "group_column": group_column,
        "value_column": value_column,
        "rows": rows,
        "total": total,
        "record_count": int(len(subset)),
        "missing_groups": [value for value in requested if value not in present],
    }


def _concentration_result(work: pd.DataFrame, plan: Dict[str, Any]) -> Dict[str, Any]:
    group_column = plan["group_column"]
    value_column = plan.get("value_column")
    grouped = _grouped_values(work, group_column, value_column).sort_values(ascending=False)
    total = float(grouped.sum())
    rows = []
    cumulative = 0.0
    for key, value in grouped.head(plan["limit"]).items():
        numeric = float(value)
        cumulative += numeric
        rows.append(
            {
                "group": to_json_safe(key),
                "value": numeric,
                "share_pct": numeric / total * 100 if total else None,
                "cumulative_pct": cumulative / total * 100 if total else None,
            }
        )
    top_share = rows[0]["share_pct"] if rows else None
    two_share = sum(row["value"] for row in rows[:2]) / total * 100 if total else None
    return {
        "operation": "concentration",
        "group_column": group_column,
        "value_column": value_column,
        "rows": rows,
        "total": total,
        "top_share_pct": top_share,
        "top2_share_pct": two_share,
        "record_count": int(len(work)),
    }


def _insights_result(frame: pd.DataFrame, plan: Dict[str, Any], work: pd.DataFrame) -> Dict[str, Any]:
    numeric = [
        str(column) for column in work.columns
        if pd.api.types.is_numeric_dtype(work[column])
    ]
    categorical = [
        str(column) for column in work.columns
        if not pd.api.types.is_numeric_dtype(work[column])
    ]
    value_column = plan.get("value_column") or (numeric[0] if numeric else None)
    group_column = plan.get("group_column") or (categorical[0] if categorical else None)
    date_column = plan.get("date_column") or find_date_column(work)

    concentration = []
    if group_column:
        concentration = _concentration_result(work, {**plan, "group_column": group_column,
                                                     "value_column": value_column, "limit": 5})["rows"]

    trend = []
    if date_column and value_column:
        trend = _period_result(
            work,
            {**plan, "date_column": date_column, "value_column": value_column,
             "granularity": "month"},
            work,
            "trend",
        )["rows"][-6:]

    outliers = {}
    if value_column:
        series = work[value_column].dropna()
        if len(series) >= 4:
            q1, q3 = series.quantile(0.25), series.quantile(0.75)
            iqr = q3 - q1
            threshold = float(q3 + 1.5 * iqr)
            count = int((series > threshold).sum())
            outliers = {
                "column": value_column,
                "upper_threshold": round(threshold, 2),
                "count": count,
                "pct_of_records": round(count / len(series) * 100, 2),
            }

    return {
        "operation": "insights",
        "record_count": int(len(work)),
        "columns_used": [column for column in (value_column, group_column, date_column) if column],
        "total_value": float(work[value_column].dropna().sum()) if value_column else None,
        "concentration": concentration,
        "trend": trend,
        "outliers": outliers,
        "data_quality": {
            "missing_values": int(work.isna().sum().sum()),
            "duplicate_rows": int(work.duplicated().sum()),
        },
    }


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

    elif operation in ("period", "trend"):
        result = _period_result(frame, plan, work, operation)

    elif operation == "period_compare":
        result = _period_compare_result(frame, plan, work)

    elif operation == "compare":
        result = _compare_result(work, plan)

    elif operation == "concentration":
        result = _concentration_result(work, plan)

    elif operation == "insights":
        result = _insights_result(frame, plan, work)

    else:  # columns
        result.update(
            {
                "columns": [str(column) for column in frame.columns],
                "column_count": int(len(frame.columns)),
                "record_count": int(len(frame)),
            }
        )

    return result, applied


def deterministic_answer(
    question: str,
    plan: Dict[str, Any],
    result: Dict[str, Any],
    dataset_name: str,
    currency: Optional[Dict[str, Any]] = None,
) -> str:
    """Grounded wording, using only numbers produced by Pandas."""
    def money(value: Any) -> str:
        if value is None:
            return "not available"
        return format_money(value, currency) if currency else f"{float(value):,.2f}"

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

    if operation in ("period", "trend"):
        rows = result["rows"]
        if not rows:
            return "No dated records were available for a period analysis."
        lines = [f"**Direct Answer:** {len(rows)} {result['granularity']}(ly) periods were found for '{result['value_column'] or result['date_column']}'."]
        lines.append("**Key Findings**")
        for row in rows[-5:]:
            change = (
                f", {row['change_pct']:+.2f}% vs prior period"
                if row.get("change_pct") is not None else ""
            )
            lines.append(f"- {row['period']}: {money(row['value'])}{change}" if row["value"] is not None else f"- {row['period']}: not available")
        lines.append(f"**Business Explanation**\nGrouped by {result['date_column']} and calculated from {result['record_count']:,} valid records.")
        if result.get("excluded_dates"):
            lines.append(f"**Observation**\n{result['excluded_dates']:,} records with unparseable dates were excluded.")
        return "\n\n".join(lines)

    if operation == "period_compare":
        if not result.get("previous_available"):
            return (
                f"**Direct Answer:** {money(result['current'])} in {result['rows'][0]['period']}. "
                f"**Observation**\nNo comparable data was available for {result['rows'][1]['period']}, "
                "so a change cannot be calculated."
            )
        direction = "increase" if (result.get("change") or 0) >= 0 else "decrease"
        lines = [
            f"**Direct Answer:** {money(result['current'])} in {result['rows'][0]['period']}, "
            f"a {abs(result['change_pct']):.2f}% {direction} from {money(result['previous'])} "
            f"in {result['rows'][1]['period']}.",
            "**Key Findings**",
            f"- Current period: {money(result['current'])}",
            f"- Previous period: {money(result['previous'])}",
            f"- Change: {money(result['change'])} ({result['change_pct']:+.2f}%)",
            f"**Business Explanation**\nCompared consecutive {result['granularity']}ly periods using {result['date_column']}.",
        ]
        return "\n\n".join(lines)

    if operation in ("compare", "concentration"):
        rows = result["rows"]
        if not rows:
            return "No values were available for this comparison."
        lines = ["**Direct Answer:**"]
        if operation == "concentration":
            lines[0] += (
                f"'{rows[0]['group']}' accounts for {rows[0]['share_pct']:.2f}% of "
                f"'{result['value_column']}'." if rows[0].get("share_pct") is not None
                else f"'{rows[0]['group']}' leads the ranking."
            )
        else:
            lines[0] += f"Compared {len(rows)} values of '{result['group_column']}'."
        lines.append("**Key Findings**")
        for row in rows:
            share = f" ({row['share_pct']:.2f}%)" if row.get("share_pct") is not None else ""
            lines.append(f"- {row['group']}: {money(row['value'])}{share}")
        lines.append(
            f"**Business Explanation**\nBased on {result['record_count']:,} records from '{result['group_column']}'."
        )
        return "\n\n".join(lines)

    if operation == "insights":
        concentration = result["concentration"]
        outliers = result.get("outliers") or {}
        lines = [
            f"**Direct Answer:** {result['record_count']:,} records were reviewed across "
            f"{len(result['columns_used'])} analysed fields."
        ]
        lines.append("**Key Findings**")
        if concentration:
            for row in concentration[:3]:
                share = f" ({row['share_pct']:.2f}%)" if row.get("share_pct") is not None else ""
                lines.append(f"- {row['group']}: {money(row['value'])}{share}")
        if outliers.get("count"):
            lines.append(
                f"- {outliers['count']:,} values in '{outliers['column']}' exceed the "
                f"statistical threshold of {outliers['upper_threshold']:,.2f}."
            )
        lines.append("**Observation**")
        lines.append(
            f"Missing values: {result['data_quality']['missing_values']:,}; "
            f"duplicate rows: {result['data_quality']['duplicate_rows']:,}. "
            "These are data-quality indicators, not confirmed errors."
        )
        return "\n\n".join(lines)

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
        if re.search(
            r"\b(total|sum|calculate|how much|spend|spent|receive|received|paid|"
            r"payment|payments|expenditure|expense|expenses)\b", q
        ):
            agg = "sum"
        elif re.search(r"\b(average|mean|avg)\b", q):
            agg = "mean"
        elif re.search(r"\b(minimum|lowest|min|smallest)\b", q):
            agg = "min"
        elif re.search(r"\b(maximum|highest|max|largest)\b", q):
            agg = "max"

        date_words = re.search(
            r"\b(date|month|year|time|period|trend|quarter|week|daily|monthly|yearly|quarterly)\b", q
        )
        date_candidates = [
            c for c in columns
            if any(hint in c.lower() for hint in ("date", "time", "month", "year", "period", "posted"))
        ]
        date_col = next(
            (c for c in date_candidates if re.search(rf"\b{re.escape(c.lower())}\b", q)), None
        ) or (find_date_column(frame) if date_words else None)
        granularity = (
            "year" if re.search(r"\byearly|annual|by year\b", q)
            else "quarter" if re.search(r"\bquarterly|by quarter\b", q)
            else "month"
        )
        if re.search(r"\b(this|current|last|previous|prior)\s+(month|quarter|year)\b", q) and date_col:
            raw["operation"] = "period_compare"
            raw["date_column"] = date_col
            raw["granularity"] = granularity
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif re.search(r"\b(monthly|month by month|quarterly|yearly|annual|weekly|daily|over time|trend|by month|by year)\b", q) and date_col:
            raw["operation"] = "trend"
            raw["date_column"] = date_col
            raw["granularity"] = granularity
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif re.search(r"\b(account for most|concentration|share of|largest share|top share)\b", q) and categorical:
            raw["operation"] = "concentration"
            raw["group_column"] = mentioned(categorical) or categorical[0]
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)

        group_col = mentioned(categorical)
        compare = any(word in q for word in ("which", "compare", "by ", "per ", "group", "breakdown"))
        if raw["operation"] == "unknown" and compare and group_col and categorical:
            raw["operation"] = "group_by"
            raw["group_column"] = group_col
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif any(word in q for word in ("sort", "order", "top ", "rank")) and raw["operation"] == "unknown":
            raw["operation"] = "sort"
            raw["sort_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
            raw["ascending"] = any(word in q for word in ("lowest", "ascending", "smallest"))
        elif agg and raw["operation"] == "unknown":
            raw["operation"] = agg
            raw["value_column"] = mentioned(numeric) or (numeric[0] if numeric else None)
        elif mentioned(columns) and raw["operation"] == "unknown":
            raw["operation"] = "filter"
        elif "column" in q and raw["operation"] == "unknown":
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
