"""Hindsight memory layer for Vouch AI.

Uses the official Python client API:

    from hindsight_client import Hindsight
    with Hindsight(base_url=..., api_key=..., timeout=...) as client:
        client.retain(bank_id=..., content=..., context=..., metadata=...)
        response = client.recall(bank_id=..., query=..., max_tokens=...)
        for item in response.results:
            item.text

One memory bank per business: ``bank_id`` defaults to HINDSIGHT_BANK_ID.
The client is optional. If it is not installed, not configured, or unreachable,
both functions fail soft so the dashboard keeps working unchanged.

Environment variables:
    HINDSIGHT_API_KEY    required to enable memory
    HINDSIGHT_BASE_URL   Hindsight Cloud or self-hosted URL (check the docs)
    HINDSIGHT_BANK_ID    default bank, one per business
    HINDSIGHT_TIMEOUT    seconds; retain waits for processing, so use 30
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_BANK_ID = "vouch-ai-business"
# Set HINDSIGHT_BASE_URL in .env. Confirm the Cloud URL in the Hindsight docs.
DEFAULT_BASE_URL = "https://api.hindsight.ai"
DEFAULT_TIMEOUT = "30"

# Strong markers: the message is almost certainly a correction or a standing
# preference. Weak markers could just as well appear in an ordinary data
# question ("show all overdue invoices"), so they only make the message
# ambiguous and the caller decides (for example with an LLM classifier).
STRONG_TRIGGERS = (
    "remember",
    "from now on",
    "note that",
    "keep in mind",
    "correction",
    "data entry error",
    "typo",
    "is wrong",
    "is incorrect",
    "correct amount",
    "correct value",
    "mistake",
    "i prefer",
    "always show",
    "always use",
    "never show",
    "never use",
)
WEAK_TRIGGERS = (
    "always",
    "never",
    "prefer",
    "should be",
    "actually",
    "instead",
    "only care",
    "focus on",
    "show all",
    "confirmed",
)


def _setting(name: str, default: str = "") -> str:
    return str(os.getenv(name, default) or "").strip()


def bank_id(business_id: Optional[str] = None) -> str:
    """Resolve the memory bank for a business."""
    if business_id and str(business_id).strip():
        return str(business_id).strip()
    return _setting("HINDSIGHT_BANK_ID", DEFAULT_BANK_ID) or DEFAULT_BANK_ID


def enabled() -> bool:
    """Hindsight is active only when an API key is configured."""
    return bool(_setting("HINDSIGHT_API_KEY"))


def _client():
    """Build a short-lived client; raises ImportError if the SDK is missing."""
    from hindsight_client import Hindsight  # type: ignore

    return Hindsight(
        base_url=_setting("HINDSIGHT_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL,
        api_key=_setting("HINDSIGHT_API_KEY"),
        timeout=float(_setting("HINDSIGHT_TIMEOUT", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT),
    )


def _run_isolated(func: Callable[[], Any]) -> Any:
    """Run a Hindsight call in its own thread and close any loop it leaves open.

    The Hindsight client drives an asyncio loop internally. Calling it from a
    thread that already runs an event loop (for example inside a FastAPI async
    endpoint) raises "This event loop is already running". A fresh worker thread
    has no running loop, so the call is safe from any context.
    """
    import asyncio

    def _wrapped() -> Any:
        try:
            return func()
        finally:
            try:
                loop = asyncio.get_event_loop()
                if not loop.is_running() and not loop.is_closed():
                    loop.close()
            except Exception:
                pass

    timeout = float(_setting("HINDSIGHT_TIMEOUT", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT) + 5
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_wrapped).result(timeout=timeout)


def retain(
    content: str,
    *,
    business_id: Optional[str] = None,
    context: Optional[str] = None,
    metadata: Optional[Dict[str, str]] = None,
) -> bool:
    """Retain one short fact. Never raises; returns True only on success."""
    text = str(content or "").strip()
    if not text or not enabled():
        return False
    def _call() -> None:
        with _client() as client:
            client.retain(
                bank_id=bank_id(business_id),
                content=text[:2000],
                context=(context or "vouch-ai")[:120],
                metadata=metadata or {"source": "vouch-ai"},
                retain_async=False,
            )

    try:
        _run_isolated(_call)
        logger.info(
            "Hindsight retain succeeded: bank=%s chars=%d", bank_id(business_id), len(text)
        )
        return True
    except ImportError:
        logger.warning("Hindsight retain skipped: hindsight-client is not installed.")
    except Exception as exc:  # network, auth, server errors - fail soft
        logger.warning("Hindsight retain failed: %s: %s", type(exc).__name__, exc)
    return False


def recall(
    query: str,
    *,
    business_id: Optional[str] = None,
    limit: int = 5,
) -> List[Dict[str, str]]:
    """Recall short facts. Never raises; returns [] when unavailable."""
    text = str(query or "").strip()
    if not text or not enabled():
        return []
    def _call() -> Any:
        with _client() as client:
            return client.recall(
                bank_id=bank_id(business_id),
                query=text[:2000],
                budget="low",
                max_tokens=600,
            )

    try:
        response = _run_isolated(_call)
        items: List[Dict[str, str]] = []
        seen_texts = set()
        for item in getattr(response, "results", None) or []:
            if isinstance(item, dict):
                fact_text, fact_type, fact_id = item.get("text"), item.get("type"), item.get("id")
            else:
                fact_text = getattr(item, "text", None)
                fact_type = getattr(item, "type", None)
                fact_id = getattr(item, "id", None)
            if fact_text and str(fact_text).strip().lower() in seen_texts:
                continue  # skip duplicate memories
            if fact_text:
                seen_texts.add(str(fact_text).strip().lower())
                items.append(
                    {
                        "text": str(fact_text)[:400],
                        "type": str(fact_type or "fact"),
                        "id": str(fact_id or ""),
                    }
                )
            if len(items) >= max(1, limit):
                break
        logger.info(
            "Hindsight recall succeeded: bank=%s items=%d", bank_id(business_id), len(items)
        )
        return items
    except ImportError:
        logger.warning("Hindsight recall skipped: hindsight-client is not installed.")
    except Exception as exc:
        logger.warning("Hindsight recall failed: %s: %s", type(exc).__name__, exc)
    return []


def _memory_category(text: str, context: Any, fact_type: Any) -> str:
    lowered = str(text or "").lower()
    scope = str(context or "").lower()
    if scope == "user-correction" or any(
        token in lowered for token in ("correction", "is wrong", "incorrect", "mistake", "typo")
    ):
        return "Correction"
    if scope == "preference" or str(text or "").startswith("General preference") or any(
        token in lowered for token in ("prefer", "always", "from now on")
    ):
        return "Preference"
    if scope == "dataset-upload" or str(text or "").startswith("Dataset '"):
        return "Dataset"
    if str(fact_type or "").lower() == "observation":
        return "Finding"
    return "Finding"


def list_memories(
    limit: int = 200,
    *,
    business_id: Optional[str] = None,
) -> List[Dict[str, str]]:
    """List stored memories via the official client. Fail soft -> []."""
    if not enabled():
        return []

    def _call() -> Any:
        with _client() as client:
            # Official API: client.list_memories(bank_id=..., limit=...)
            # Response has .items with .text, .context, .fact_type, .mentioned_at.
            return client.list_memories(
                bank_id=bank_id(business_id), limit=max(1, min(int(limit), 1000))
            )

    try:
        response = _run_isolated(_call)
        items: List[Dict[str, str]] = []
        for unit in getattr(response, "items", None) or []:
            if isinstance(unit, dict):
                text = unit.get("text")
                context = unit.get("context")
                fact_type = unit.get("fact_type") or unit.get("type")
                stamp = (
                    unit.get("mentioned_at") or unit.get("updated_at")
                    or unit.get("edited_at") or unit.get("created_at") or ""
                )
                unit_id = unit.get("id")
            else:
                text = getattr(unit, "text", None)
                context = getattr(unit, "context", None)
                fact_type = getattr(unit, "fact_type", None) or getattr(unit, "type", None)
                stamp = (
                    getattr(unit, "mentioned_at", None) or getattr(unit, "updated_at", None)
                    or getattr(unit, "edited_at", None) or getattr(unit, "created_at", None) or ""
                )
                unit_id = getattr(unit, "id", None)
            if not text:
                continue
            items.append(
                {
                    "id": str(unit_id or ""),
                    "text": str(text)[:500],
                    "type": _memory_category(str(text), context, fact_type),
                    "time": str(stamp or ""),
                }
            )
        items.sort(key=lambda item: item["time"], reverse=True)
        logger.info("Hindsight list succeeded: bank=%s items=%d", bank_id(business_id), len(items))
        return items[: max(1, limit)]
    except ImportError:
        logger.warning("Hindsight list skipped: hindsight-client is not installed.")
    except Exception as exc:
        logger.warning("Hindsight list failed: %s", type(exc).__name__)
    return []


def memory_note(items: List[Dict[str, str]]) -> str:
    """Format recalled items for a Gemini prompt."""
    if not items:
        return ""
    lines = ["Relevant memory from past sessions:"]
    lines.extend(f"- {item['text']}" for item in items[:5])
    return "\n".join(lines)


def is_correction_or_preference(question: str) -> Optional[bool]:
    """Tri-state check for a correction or standing preference.

    True  -> clearly a correction or preference (strong marker, not a question)
    None  -> ambiguous (weak marker, or a strong marker inside a question)
    False -> an ordinary message
    """
    text = str(question or "")
    lowered = text.lower()
    strong = any(token in lowered for token in STRONG_TRIGGERS)
    weak = any(token in lowered for token in WEAK_TRIGGERS)
    if strong and "?" not in text:
        return True
    if strong or weak:
        return None
    return False


def short_facts(
    question: str,
    dataset: Dict[str, Any],
    result: Dict[str, Any],
) -> List[str]:
    """Build short, row-free facts from verified results and metadata."""
    facts: List[str] = []
    dataset_name = dataset.get("name", "this dataset")
    # Column metadata is retained once, at upload time. Repeating it on every
    # chat turn filled the bank with identical duplicate memories.

    operation = result.get("operation")
    if operation in ("sum", "mean", "min", "max") and result.get("value") is not None:
        label = {"sum": "total", "mean": "average", "min": "minimum", "max": "maximum"}[operation]
        facts.append(
            f"Verified finding: the {label} of '{result.get('column')}' was "
            f"{result['value']:.2f} across {result.get('record_count', 0)} records."
        )
    elif operation == "count":
        facts.append(
            f"Verified finding: the dataset contains {result.get('record_count', 0)} records."
        )
    elif operation in ("group_by", "concentration", "compare") and result.get("rows"):
        top = result["rows"][0]
        facts.append(
            f"Verified finding: '{top.get('group')}' led "
            f"'{result.get('group_column', 'the grouping')}' at {top.get('value')}."
        )
    elif operation in ("period", "trend", "period_compare") and result.get("rows"):
        facts.append(
            f"Verified finding: period analysis was performed over {len(result['rows'])} periods "
            f"using '{result.get('date_column', 'the date column')}'."
        )
    elif operation == "duplicates":
        facts.append(
            f"Verified finding: {result.get('duplicate_rows', 0)} duplicate rows were found."
        )
    elif operation == "missing":
        facts.append(
            f"Verified finding: {dataset.get('total_missing', 0)} missing values were found."
        )

    if is_correction_or_preference(question) is True:
        facts.append(f"User preference or correction: {str(question).strip()[:300]}")
    return [fact for fact in facts if fact]