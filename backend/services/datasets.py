"""CSV validation, profiling, previews and safe dataframe loading."""

from __future__ import annotations

import io
import math
import os
from datetime import date, datetime
from typing import Any, Dict, List

import pandas as pd

from backend.storage.files import read_upload_bytes


def _max_upload_bytes() -> int:
    try:
        mb = int(os.getenv("MAX_UPLOAD_MB", "25"))
    except ValueError:
        mb = 25
    return max(1, mb) * 1024 * 1024


def validate_upload(filename: str, content: bytes) -> None:
    """Raise ValueError with a readable reason for invalid uploads."""
    if not filename or not filename.lower().endswith(".csv"):
        raise ValueError("Only .csv files are supported.")
    if not content:
        raise ValueError("The uploaded file is empty.")
    if len(content) > _max_upload_bytes():
        limit = _max_upload_bytes() // (1024 * 1024)
        raise ValueError(f"The file is too large. Maximum size is {limit} MB.")
    if b"\x00" in content:
        raise ValueError("The file contains invalid binary bytes.")


def read_csv_bytes(content: bytes) -> pd.DataFrame:
    """Parse CSV bytes with an encoding fallback. Never evaluates content."""
    last_error: Exception | None = None
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            frame = pd.read_csv(io.BytesIO(content), encoding=encoding)
            break
        except (UnicodeDecodeError, pd.errors.ParserError, ValueError) as exc:
            last_error = exc
    else:
        raise ValueError(
            f"Could not parse this CSV file: {type(last_error).__name__}. "
            "Check the file format and delimiters."
        )

    if frame.empty and len(frame.columns) == 0:
        raise ValueError("The CSV file has no columns.")
    if len(frame.columns) == 0:
        raise ValueError("The CSV file has no columns.")

    # Normalise column names to strings and remove duplicate labels, which
    # otherwise break column-based analysis in confusing ways.
    seen: Dict[str, int] = {}
    names: List[str] = []
    for index, column in enumerate(frame.columns):
        base = str(column).strip() or f"column_{index + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        names.append(base if count == 0 else f"{base}_{count + 1}")
    frame.columns = names
    return frame


def to_json_safe(value: Any) -> Any:
    """Convert numpy/pandas/date values into JSON-serializable primitives."""
    if value is None:
        return None
    if isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            return to_json_safe(value.item())
        except (ValueError, TypeError):
            pass
    if pd.isna(value):
        return None
    text = str(value)
    return text[:500]


def _looks_like_date(series: pd.Series, name: str) -> bool:
    hints = ("date", "time", "month", "year", "period", "posted")
    if not any(hint in name.lower() for hint in hints):
        return False
    sample = series.dropna().head(200)
    if sample.empty:
        return False
    try:
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        return False
    return bool(parsed.notna().mean() >= 0.6)


def classify_dtype(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "datetime"
    if pd.api.types.is_numeric_dtype(series):
        return "numeric"
    if _looks_like_date(series, str(series.name or "")):
        return "date"
    return "text"


def profile_dataframe(frame: pd.DataFrame) -> Dict[str, Any]:
    rows, column_count = int(frame.shape[0]), int(frame.shape[1])
    columns: List[Dict[str, Any]] = []
    dtypes: Dict[str, str] = {}
    missing: Dict[str, int] = {}
    total_missing = 0

    for name in frame.columns:
        series = frame[name]
        dtype = classify_dtype(series)
        missing_count = int(series.isna().sum())
        samples = [
            to_json_safe(item)
            for item in series.dropna().astype(str).unique()[:5]
        ]
        dtypes[name] = dtype
        missing[name] = missing_count
        total_missing += missing_count
        columns.append(
            {
                "name": name,
                "dtype": dtype,
                "pandas_dtype": str(series.dtype),
                "missing": missing_count,
                "missing_pct": round(missing_count / rows * 100, 2) if rows else 0.0,
                "unique": int(series.nunique(dropna=True)),
                "samples": samples,
            }
        )

    cells = rows * column_count
    completeness = round((1 - total_missing / cells) * 100, 2) if cells else 100.0
    duplicates = int(frame.duplicated().sum())

    return {
        "row_count": rows,
        "column_count": column_count,
        "columns_json": columns,
        "dtypes_json": dtypes,
        "missing_json": missing,
        "total_missing": total_missing,
        "duplicate_rows": duplicates,
        "completeness": completeness,
    }


def build_dataset_record(
    name: str,
    original_filename: str,
    content: bytes,
    storage_path: str,
) -> Dict[str, Any]:
    frame = read_csv_bytes(content)
    profile = profile_dataframe(frame)
    record = dict(profile)
    record.update(
        {
            "name": name,
            "original_filename": original_filename,
            "storage_path": storage_path,
            "file_size": len(content),
            "status": "ready",
        }
    )
    return record


def load_dataframe(dataset: Dict[str, Any]) -> pd.DataFrame:
    content = read_upload_bytes(dataset["storage_path"])
    return read_csv_bytes(content)


def preview_dataframe(
    frame: pd.DataFrame, limit: int = 100
) -> Dict[str, Any]:
    safe_limit = max(1, min(int(limit), 100))
    subset = frame.head(safe_limit)
    rows = [
        {key: to_json_safe(value) for key, value in record.items()}
        for record in subset.to_dict(orient="records")
    ]
    return {
        "columns": [str(column) for column in frame.columns],
        "rows": rows,
        "returned": len(rows),
        "total_rows": int(frame.shape[0]),
        "truncated": len(rows) < int(frame.shape[0]),
    }


def suggested_questions(dataset: Dict[str, Any]) -> List[str]:
    """Generate useful starter questions from the real dataset columns."""
    columns = dataset.get("columns_json") or []
    numeric = [c["name"] for c in columns if c.get("dtype") == "numeric"]
    categorical = [c["name"] for c in columns if c.get("dtype") in ("text", "boolean")]
    all_names = [c["name"] for c in columns]

    dates = [c["name"] for c in columns if c.get("dtype") in ("date", "datetime")]
    questions = ["How many records are present?"]
    if numeric and categorical:
        questions.append(f"Which {categorical[0]} accounts for most of the {numeric[0]}?")
    if numeric:
        questions.append(f"Calculate the total {numeric[0]}.")
        questions.append(f"What is the average {numeric[0]}?")
    if dates and numeric:
        questions.append(f"How has {numeric[0]} changed by month?")
    if numeric and dates:
        questions.append(f"How much did we spend this month compared with last month?")
    if categorical:
        questions.append(f"Which {categorical[0]} has the highest value?")
    questions.append("Identify missing values.")
    questions.append("Find duplicate records.")
    if all_names:
        questions.append(f"List the columns in this dataset ({len(all_names)} total).")
    return questions[:8]
