"""General intent classification for the Vouch AI copilot.

The intent is decided from what the message asks, never from whether a dataset
is selected. A small rule engine handles ordinary messages without an LLM; an
LLM with a strict JSON schema is used only for genuinely ambiguous cases.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import hindsight_memory
from backend.services.analysis import SUPPORTED
from llm import LLMError, call_llm

DATA_QUESTION = "data_question"
MEMORY_STATEMENT = "memory_statement"
MEMORY_QUERY = "memory_query"
CHITCHAT = "chitchat"
UNSUPPORTED = "unsupported"

_INTENT_SCHEMA = """Classify one chat message for a business data assistant.
Return ONLY JSON: {"intent": "data_question|memory_statement|memory_query|chitchat|unsupported"}.
memory_statement: a standing preference or correction the user wants remembered.
memory_query: the user asks what the assistant remembers.
chitchat: greeting, thanks, small talk, capability or general dataset overview question.
unsupported: a request to perform a financial action the assistant cannot perform.
data_question: a question that should be answered from uploaded data."""

# General analysis vocabulary derived from the supported operation set, not
# from example sentences. These signal that a message is about the data.
_DATA_CUES = {
    "count", "total", "sum", "average", "mean", "minimum", "min", "maximum",
    "max", "group", "filter", "sort", "rank", "duplicate", "missing", "null",
    "unique", "distinct", "compare", "concentration", "trend", "period",
    "month", "quarter", "year", "week", "record", "row", "column", "value",
    "amount", "spend", "spent", "spending", "expense", "cost", "price",
    "revenue", "payment", "invoice", "tax", "gst", "vendor", "category",
    "region", "how many", "how much", "highest", "lowest", "breakdown",
    "distribution", "outlier", "profile", "schema", "unusual", "pattern",
    "anomaly", "insight", "risk", "relationship", "analyse", "analyze",
}
_ACTION_CUES = {
    "approve", "pay", "payment", "transfer", "delete", "modify", "update",
    "cancel", "refund", "issue", "send", "execute", "commit", "authorise",
    "authorize",
}
_MEMORY_CUES = {
    "remember", "memory", "memories", "saved", "recall", "store", "learned",
    "preference", "correction", "note that", "from now on",
}
_HELP_CUES = {
    "can you", "what can", "help", "abilities", "support", "how do you work",
    "what do you do", "who are you", "what are you", "capabilities",
}


@dataclass(frozen=True)
class Intent:
    name: str
    topic: str = ""  # help | overview | chat | action | memory | data


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9_]+", str(text or "").lower())


def _has(text: str, cues: set) -> bool:
    tokens = set(_tokens(text))
    return bool(tokens & cues) or any(cue in str(text or "").lower() for cue in cues if " " in cue)


def _dataset_columns(dataset: Optional[Dict[str, Any]]) -> List[str]:
    if not dataset:
        return []
    return [
        str(column.get("name", "")).lower()
        for column in (dataset.get("columns_json") or [])
        if str(column.get("name", "")).strip()
    ]


def rule_based(text: str, dataset: Optional[Dict[str, Any]] = None) -> Intent:
    """Decide an intent from the message itself, with no dataset dependency.

    The dataset is only consulted to see whether the message names a real
    column. A selected dataset never makes a non-data message into a data
    question.
    """
    raw = str(text or "")
    lowered = raw.lower()

    verdict = hindsight_memory.is_correction_or_preference(raw)
    if verdict is True:
        return Intent(MEMORY_STATEMENT, "memory")
    if _has(raw, _MEMORY_CUES) and _is_question_about_memory(raw):
        return Intent(MEMORY_QUERY, "memory")

    # An explicit financial action is never a data question.
    if _has(raw, _ACTION_CUES) and not _has(raw, {"how", "what", "why", "show", "list"}):
        return Intent(UNSUPPORTED, "action")

    columns = _dataset_columns(dataset)
    names_columns = any(name in lowered for name in columns)
    has_data_cue = _has(raw, _DATA_CUES) or bool(re.search(r"\d", raw))
    if names_columns or has_data_cue:
        return Intent(DATA_QUESTION, "data")

    # No data signal: ordinary conversation about the assistant or the file.
    if _has(raw, _HELP_CUES):
        return Intent(CHITCHAT, "help")
    if re.search(r"\b(this|the|your)\s+(dataset|file|data|spreadsheet|csv|table)\b", lowered):
        return Intent(CHITCHAT, "overview")
    # A factual question with no data signal and no reference to the assistant
    # is outside the uploaded data, so it is unsupported rather than a data
    # question. This is a structural rule, not a list of example sentences.
    if re.search(r"\?|\b(what|who|where|when|why|how)\b", lowered) \
            and not re.search(r"\b(you|your)\b", lowered):
        return Intent(UNSUPPORTED, "action")
    return Intent(CHITCHAT, "chat")


def _is_question_about_memory(text: str) -> bool:
    lowered = str(text or "").lower()
    return bool(re.search(
        r"\b(what|show|list|recall|tell)\b.*\b(remember|memory|memories|saved|store|learned)\b"
        r"|\b(do you remember|what do you remember|what have you saved)\b", lowered
    ))


def classify(text: str, dataset: Optional[Dict[str, Any]] = None) -> Intent:
    """Classify a message, using an LLM only when local rules are uncertain.

    Local rules are authoritative for clear data questions, actions, memory
    statements and ordinary conversation. Ambiguous messages (for example a
    possible preference) are sent to the LLM with a strict schema. If the LLM
    is unavailable, the rule-based answer is always returned.
    """
    local = rule_based(text, dataset)
    verdict = hindsight_memory.is_correction_or_preference(text)
    confident = local.topic in {"data", "memory", "action", "help", "overview"} \
        or len(_tokens(text)) <= 8
    if verdict is not None or confident:
        return local

    try:
        raw = call_llm(_INTENT_SCHEMA, str(text or ""), operation="intent_classification")
        cleaned = raw.strip()
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
        if fence:
            cleaned = fence.group(1).strip()
        candidate = json.loads(cleaned).get("intent")
        if candidate in (DATA_QUESTION, MEMORY_STATEMENT, MEMORY_QUERY, CHITCHAT, UNSUPPORTED):
            return Intent(candidate, "llm")
    except (LLMError, ValueError, TypeError, AttributeError):
        pass
    return local


def help_text() -> str:
    """Short capability answer built from the real supported operations."""
    labels = {
        "count": "count records", "sum": "totals", "mean": "averages",
        "min": "minimums", "max": "maximums", "group_by": "grouping",
        "filter": "filtering", "sort": "sorting", "duplicates": "duplicate checks",
        "missing": "missing-value checks", "describe": "summaries",
        "distinct": "unique values", "columns": "column lists",
        "period": "period reports", "trend": "trends",
        "period_compare": "period comparisons", "compare": "comparisons",
        "concentration": "concentration analysis", "insights": "business insights",
    }
    parts = [labels.get(operation, operation.replace("_", " ")) for operation in sorted(SUPPORTED)]
    return (
        "Vouch AI can analyse your data using " + ", ".join(parts) +
        ". I verify every figure with Python and I never approve or pay anything."
    )
