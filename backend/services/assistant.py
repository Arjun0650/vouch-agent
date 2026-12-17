"""Dataset-aware question answering with tiered routing.

SIMPLE   -> cached metadata or cached DataFrame, deterministic reply, no LLM.
MODERATE -> local question parser + controlled Pandas, deterministic reply.
COMPLEX  -> Gemini plan + controlled Pandas + Gemini explanation (grounded).

All numbers are produced by Pandas or stored dataset metadata; never by the LLM.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import pandas as pd

from backend.database import datasets as datasets_db
from backend.database import history as history_db
from backend.errors import DatasetNotFoundError
from backend.services.analysis import (
    AGGREGATIONS,
    AnalysisError,
    deterministic_answer,
    execute_plan,
    question_to_plan,
    validate_plan,
)
from backend.services.cache import cache
from backend.services.fastpath import METADATA_KINDS, answer as fast_answer
from backend.services.perf import StageTimer
from backend.services.planner import build_plan
from backend.services.response import generate_answer
from backend.services.routing import (
    COMPLEX,
    MODERATE,
    SIMPLE,
    Route,
    classify,
)

logger = logging.getLogger(__name__)


def _confident_local_plan(question: str, plan: Dict[str, Any], frame: pd.DataFrame) -> bool:
    """Avoid answering a nuanced question with a guess from the local parser."""
    operation = plan["operation"]
    if operation == "unknown":
        return False
    if operation == "filter" and not plan["filters"]:
        return False
    if operation == "group_by" and not plan["group_column"]:
        return False
    if operation == "sort" and not plan["sort_column"]:
        return False
    if operation in AGGREGATIONS:
        numeric = [
            str(column)
            for column in frame.columns
            if pd.api.types.is_numeric_dtype(frame[column])
        ]
        chosen = plan.get("value_column")
        if chosen not in numeric:
            return False
        # A local aggregation is only safe when the question names the field.
        if not chosen or chosen.lower() not in (question or "").lower():
            return False
    return True


def answer_dataset_question(
    question: str,
    dataset_id: int,
    conversation_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Answer a dataset question using the cheapest reliable route."""
    timer = StageTimer(dataset_id)
    timer.mark("request_received")

    dataset = cache.metadata(dataset_id)
    if dataset is None:
        raise DatasetNotFoundError(f"Dataset {dataset_id} was not found.")
    timer.mark("dataset_metadata")

    route = classify(question, dataset)
    timer.mark("question_routed", tier=route.tier, kind=route.kind)

    frame: Optional[pd.DataFrame] = None
    plan: Optional[Dict[str, Any]] = None
    result: Dict[str, Any] = {}
    applied: list = []
    answer = ""
    supported = True
    source = ""

    try:
        # Metadata-only SIMPLE questions do not even read the CSV file.
        if route.tier == SIMPLE and route.kind in METADATA_KINDS:
            fast = fast_answer(question, route, dataset, None)
            if fast is not None:
                answer, plan, result, supported = fast.reply, fast.plan, fast.result, fast.supported
                source = "deterministic"

        if not source:
            frame, cache_hit = cache.frame(dataset, return_hit=True)
            timer.mark("dataset_loaded", cache_hit=cache_hit)

            if route.tier == SIMPLE:
                fast = fast_answer(question, route, dataset, frame)
                if fast is not None:
                    answer, plan, result, supported = fast.reply, fast.plan, fast.result, fast.supported
                    source = "deterministic"
                    if route.kind in ("aggregate", "aggregate_range"):
                        timer.mark("pandas_execution")

            if not source and route.tier == MODERATE:
                local_plan = None
                try:
                    local_plan = validate_plan(question_to_plan(question, frame), frame)
                except AnalysisError:
                    pass
                if local_plan is not None and _confident_local_plan(question, local_plan, frame):
                    plan = local_plan
                    result, applied = execute_plan(frame, plan)
                    timer.mark("pandas_execution")
                    answer = deterministic_answer(question, plan, result, dataset["name"])
                    source = "deterministic-local"
                else:
                    # Escalate only when the local parser cannot be trusted.
                    route = Route(COMPLEX, "gemini", "escalated")
                    timer.mark("question_routed", tier=route.tier, kind=route.kind, escalated=True)

            if not source and route.tier == COMPLEX:
                plan, plan_source = build_plan(question, dataset, frame)
                if plan_source == "gemini":
                    timer.mark("gemini_plan")
                result, applied = execute_plan(frame, plan)
                timer.mark("pandas_execution")
                answer, answer_source = generate_answer(question, dataset, plan, result, applied)
                if answer_source == "gemini":
                    timer.mark("response_generation")
                source = f"{plan_source}/{answer_source}"

    except AnalysisError as exc:
        supported = False
        answer = (
            f"{exc} I can only answer questions grounded in this dataset's columns "
            "using counting, totals, averages, grouping, filtering, sorting, "
            "duplicate checks and missing-value checks."
        )
        result = {}
        source = "validation"

    available_columns = (
        [str(column) for column in frame.columns]
        if frame is not None
        else [str(column.get("name", "")) for column in (dataset.get("columns_json") or [])]
    )
    relevant = [
        column
        for column in (
            (plan or {}).get("value_column"),
            (plan or {}).get("group_column"),
            (plan or {}).get("sort_column"),
        )
        if column
    ]
    relevant += [item["column"] for item in applied]
    supporting = {
        "columns": list(dict.fromkeys(relevant)) or available_columns,
        "filters": applied,
        "record_count": result.get("record_count", dataset.get("row_count", 0)),
        "results": result,
        "dataset_rows": result.get("dataset_rows", dataset.get("row_count", 0)),
        "supported": supported,
    }

    conversation = history_db.get_conversation(conversation_id) if conversation_id else None
    if conversation is None:
        conversation_id = history_db.create_conversation(
            dataset_id, dataset["name"], question[:80]
        )
    persistence = {
        "supported": supported,
        "plan": plan,
        "supporting": supporting,
        "source": source,
    }
    if not supported:
        persistence["error"] = answer
    history_db.add_exchange(conversation_id, question, answer, persistence)

    timer.finish(route.tier, source, int(supporting["record_count"] or 0))
    return {
        "reply": answer,
        "intent": "analysis",
        "supported": supported,
        "dataset_id": dataset_id,
        "dataset_name": dataset["name"],
        "conversation_id": conversation_id,
        "plan": plan,
        "supporting": supporting,
        "source": source,
    }
