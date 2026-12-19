"""Dataset-aware conversational business copilot orchestration.

Intent is decided from the message itself, never from the dataset picker.
SIMPLE   -> cached metadata / DataFrame, deterministic reply, no LLM.
MODERATE -> local analytical engine (Pandas) with a professional explanation.
COMPLEX  -> Gemini plan, controlled Pandas execution, verified explanation.

Small talk and capability questions never reach the planner or Hindsight recall.
All numbers are produced by Pandas or stored dataset metadata.
"""

from __future__ import annotations

import asyncio
import logging
import re
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import pandas as pd

import hindsight_memory
from backend.data.source import load_view
from backend.database import history as history_db
from backend.errors import DatasetNotFoundError
from backend.services.analysis import (
    AGGREGATIONS,
    AnalysisError,
    execute_plan,
    find_date_column,
    question_to_plan,
    validate_plan,
)
from backend.services.cache import cache
from backend.services import chitchat as chitchat_service
from backend.services.context import ResolvedQuestion, build_context, resolve_question
from backend.services.explanation import build_explanation, follow_up_questions
from backend.services.fastpath import METADATA_KINDS, answer as fast_answer
from backend.services import intent as intent_service
from backend.services.perf import StageTimer
from backend.services.planner import PlanUnavailableError, build_plan
from backend.services.response import generate_answer
from backend.services.routing import COMPLEX, MODERATE, SIMPLE, Route, classify

logger = logging.getLogger(__name__)

DATA_QUESTION = intent_service.DATA_QUESTION
MEMORY_STATEMENT = intent_service.MEMORY_STATEMENT
MEMORY_QUERY = intent_service.MEMORY_QUERY
CHITCHAT = intent_service.CHITCHAT
UNSUPPORTED = intent_service.UNSUPPORTED


def _column_names(dataset: Dict[str, Any]) -> List[str]:
    return [str(column.get("name", "")) for column in (dataset.get("columns_json") or [])]


def _relevant_memories(items: List[Dict[str, Any]], dataset: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Only dataset-specific facts and general preferences are usable here."""
    names = _column_names(dataset)
    dataset_name = str(dataset.get("name") or "").lower()
    general = (
        "general preference", "prefer", "always", "from now on",
        "correction", "remember", "note that",
    )
    relevant = []
    for item in items or []:
        text = str(item.get("text") or "").lower()
        if any(word in text for word in general) or (dataset_name and dataset_name in text) \
                or any(name.lower() in text for name in names):
            relevant.append(item)
    return relevant


def _conversational_reply(
    intent: intent_service.Intent,
    dataset: Dict[str, Any],
    memories: List[Dict[str, Any]],
) -> str:
    name = dataset.get("name") or "this dataset"
    columns = _column_names(dataset)

    if intent.topic == "help":
        column_text = ", ".join(columns[:6]) + (" …" if len(columns) > 6 else "")
        return (
            f"{intent_service.help_text()} I can work with {name}; its fields include {column_text}."
        )

    if intent.name == MEMORY_QUERY:
        if not memories:
            return "I don't have any saved memories for this workspace yet."
        lines = [str(item.get("text") or "").strip() for item in memories[:5]]
        lines = [line for line in lines if line]
        return "Here is what I remember: " + "; ".join(lines) + "." if lines else \
            "I have memories saved, but none I can show right now."

    if intent.topic == "overview":
        column_text = ", ".join(columns[:12]) + (" …" if len(columns) > 12 else "")
        return (
            f"This is {name}. It has these fields: {column_text}. "
            "Ask me about totals, groups, filters or missing values."
        )

    if intent.name == UNSUPPORTED:
        examples = ", ".join(f"'{q}'" for q in _suggestions(dataset)[:2])
        return (
            "I can't answer that — I can't approve, pay, delete or change financial records, "
            "which needs a separate authorised workflow. I can only analyse the data you provide; "
            "for example " + examples + "."
        )

    # Greetings, thanks and ordinary small talk: short and natural.
    return (
        f"I'm here and ready to help with {name}. "
        "Ask me about its columns, totals, trends or anything unusual."
    )


def _suggestions(dataset: Dict[str, Any]) -> List[str]:
    columns = dataset.get("columns_json") or []
    numeric = [str(c.get("name")) for c in columns if c.get("dtype") == "numeric"]
    categorical = [str(c.get("name")) for c in columns if c.get("dtype") != "numeric"]
    questions = []
    if categorical and numeric:
        questions.append(f"Which {categorical[0]} has the highest {numeric[0]}?")
    if numeric:
        questions.append(f"What is the total {numeric[0]}?")
    questions.append("Identify missing values.")
    return questions[:3]


def _confident_local_plan(question: str, plan: Dict[str, Any], frame: pd.DataFrame) -> bool:
    """Refuse to answer nuanced questions with a guess from the local parser."""
    operation = plan["operation"]
    if operation == "unknown":
        return False
    if operation == "filter" and not plan["filters"]:
        return False
    if operation == "group_by" and not plan["group_column"]:
        return False
    if operation == "sort" and not plan["sort_column"]:
        return False
    if operation in ("period", "trend", "period_compare") and not plan.get("date_column"):
        return False
    if operation in ("compare", "concentration") and not plan.get("group_column"):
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
        if not chosen or chosen.lower() not in (question or "").lower() and len(numeric) != 1:
            return False
    return True


def _context_note(resolved: ResolvedQuestion) -> str:
    if not resolved.context_used:
        return ""
    return "; ".join(resolved.context_used)


def answer_dataset_question(
    question: str,
    dataset_id: int,
    conversation_id: Optional[int] = None,
    use_memory: bool = True,
    memory_future: Optional[Future] = None,
) -> Dict[str, Any]:
    """Answer a message using the cheapest reliable route for its intent."""
    timer = StageTimer(dataset_id)
    timer.mark("request_received")

    dataset = cache.metadata(dataset_id)
    if dataset is None:
        raise DatasetNotFoundError(f"Dataset {dataset_id} was not found.")
    timer.mark("dataset_metadata")
    timer.mark("cache_lookup", entries=cache.stats().get("metadata_entries", 0))

    prior_messages = (
        history_db.get_messages(conversation_id) if conversation_id else []
    )
    context = build_context(prior_messages)
    resolved = resolve_question(question, context, dataset)
    timer.mark("context_resolved")

    # Intent depends on the message, not on the selected dataset.
    intent = intent_service.classify(question, None)
    timer.mark("intent_classified", intent=intent.name)
    tier_label = "conversational" if intent.name != DATA_QUESTION else "data"

    memories_used: List[Dict[str, Any]] = []
    shown_memories: List[Dict[str, Any]] = []
    memory_events: List[Dict[str, Any]] = []
    recall_future: Optional[Any] = None
    executor: Optional[ThreadPoolExecutor] = None

    if memory_future is not None:
        try:
            memories_used = memory_future.result() or []
        except Exception:
            memories_used = []
        if memories_used:
            memory_events.append({"type": "RECALL", "count_or_text": len(memories_used)})
        timer.mark("memory_recall", items=len(memories_used))
    elif use_memory and intent.name == MEMORY_QUERY:
        memories_used = hindsight_memory.recall(question)
        if memories_used:
            memory_events.append({"type": "RECALL", "count_or_text": len(memories_used)})
        timer.mark("memory_recall", items=len(memories_used))
    elif use_memory and intent.name == DATA_QUESTION:
        # Recall overlaps with routing and local analysis.
        executor = ThreadPoolExecutor(max_workers=1)
        recall_future = executor.submit(hindsight_memory.recall, question)

    def finish_memory(wait: bool = True) -> None:
        nonlocal memories_used
        if recall_future is not None and wait:
            try:
                memories_used = recall_future.result() or []
            except Exception:
                memories_used = []
            if memories_used:
                memory_events.append({"type": "RECALL", "count_or_text": len(memories_used)})
            timer.mark("memory_recall", items=len(memories_used))
        if executor is not None:
            executor.shutdown(wait=False)

    def respond(
        reply: str,
        supported: bool,
        source: str,
        plan: Optional[Dict[str, Any]],
        result: Dict[str, Any],
        applied: List[Dict[str, Any]],
        follow_ups: List[str],
        needs_clarification: bool = False,
        available_columns: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        finish_memory(wait=source not in ("deterministic", "deterministic-local"))
        columns = available_columns or _column_names(dataset)
        relevant = [
            column
            for column in (
                (plan or {}).get("value_column"),
                (plan or {}).get("group_column"),
                (plan or {}).get("sort_column"),
                (plan or {}).get("date_column"),
            )
            if column
        ]
        relevant += [item["column"] for item in applied]
        supporting = {
            "columns": list(dict.fromkeys(relevant)) or columns,
            "filters": applied,
            "record_count": result.get("record_count", dataset.get("row_count", 0)),
            "results": result,
            "dataset_rows": result.get("dataset_rows", dataset.get("row_count", 0)),
            "supported": supported,
        }
        conversation = (
            history_db.get_conversation(conversation_id) if conversation_id else None
        )
        if conversation is None:
            conversation_id_local = history_db.create_conversation(
                dataset_id, dataset["name"], question[:80]
            )
        else:
            conversation_id_local = conversation_id
        persistence = {
            "supported": supported,
            "plan": plan,
            "supporting": supporting,
            "source": source,
            "follow_ups": follow_ups,
            "context_used": resolved.context_used,
            "memories_used": shown_memories,
            "memory_events": list(memory_events),
        }
        if not supported:
            persistence["error"] = reply

        if use_memory and source != "conversational" and intent.name == DATA_QUESTION:
            facts = hindsight_memory.short_facts(question, dataset, result)
            if facts and hindsight_memory.retain(
                "; ".join(facts),
                context="vouch-chat-turn",
                metadata={"source": "chat", "dataset_id": str(dataset_id)},
            ):
                memory_events.append(
                    {"type": "RETAIN", "count_or_text": f"Retained {len(facts)} fact(s) for {dataset['name']}"}
                )
        persistence["memory_events"] = list(memory_events)
        history_db.add_exchange(conversation_id_local, question, reply, persistence)
        timer.mark("save")
        timer.finish(
            tier_label,
            source,
            int(supporting["record_count"] or 0),
            intent=intent.name,
            cache_hits=cache.stats().get("frame_hits", 0),
        )
        return {
            "reply": reply,
            "intent": intent.name,
            "supported": supported,
            "needs_clarification": needs_clarification,
            "dataset_id": dataset_id,
            "dataset_name": dataset["name"],
            "conversation_id": conversation_id_local,
            "plan": plan,
            "supporting": supporting,
            "source": source,
            "follow_ups": follow_ups,
            "context_used": resolved.context_used,
            "memories_used": shown_memories,
            "memory_events": list(memory_events),
        }

    # Ordinary conversation never reaches the data planner or Hindsight recall.
    if intent.name != DATA_QUESTION:
        if intent.name == MEMORY_QUERY:
            shown_memories = memories_used
        elif intent.name == MEMORY_STATEMENT:
            scoped, statement = _scope_memory(question, dataset)
            if not use_memory:
                reply = f"Memory is off for this chat, so I haven't saved that. {statement}."
            else:
                saved = hindsight_memory.retain(
                    scoped,
                    context="user-correction",
                    metadata={"source": "chat", "dataset_id": str(dataset_id)},
                )
                if saved:
                    memory_events.append({"type": "RETAIN", "count_or_text": f"Saved: {statement}"})
                    reply = f"Noted. I've saved this and will apply it from now on. {statement}."
                else:
                    reply = f"Noted, but I couldn't save that right now. {statement}."
            return respond(
                reply, True, "conversational", None, {}, [], [],
                available_columns=_column_names(dataset),
            )
        if intent.name == CHITCHAT and intent.topic == "chat":
            recent = [
                {"role": item.get("role"), "content": item.get("content")}
                for item in (prior_messages or [])[-4:]
            ]
            reply, chat_source = chitchat_service.generate_reply(
                question, recent, dataset.get("name") or "", intent.topic
            )
            timer.mark("chitchat_reply", source=chat_source)
            return respond(
                reply, True, "conversational", None, {}, [], [],
                available_columns=_column_names(dataset),
            )

        reply = _conversational_reply(intent, dataset, memories_used)
        return respond(
            reply,
            intent.name != UNSUPPORTED,
            "conversational",
            None,
            {},
            [],
            [],
            available_columns=_column_names(dataset),
        )

    # From here on this is a real data question.
    if resolved.clarification:
        return respond(
            f"{resolved.clarification} I have not assumed a value or changed any records.",
            False, "clarification", None, {}, [], [], needs_clarification=True,
        )

    effective_question = resolved.text
    route = classify(effective_question, dataset)
    tier_label = route.tier
    timer.mark("question_routed", tier=route.tier, kind=route.kind)

    if resolved.filters and route.tier == SIMPLE:
        route = Route(MODERATE, "local_plan", "context_filter")
        tier_label = route.tier

    if resolved.comparison_values:
        try:
            view = load_view(dataset)
            timer.mark("dataset_loaded", cache_hit=view.cache_hit)
            plan = validate_plan(
                {
                    "operation": "compare",
                    "group_column": resolved.comparison_column or context.group_column,
                    "value_column": context.value_column,
                    "group_values": resolved.comparison_values,
                    "filters": [],
                },
                view.frame,
            )
            result, applied = execute_plan(view.frame, plan)
            timer.mark("pandas_execution")
            answer = build_explanation(effective_question, plan, result, dataset, resolved.context_used)
            follow_ups = follow_up_questions(effective_question, plan, result, dataset)
            return respond(answer, True, "deterministic-local", plan, result, applied, follow_ups)
        except AnalysisError as exc:
            return respond(str(exc), False, "validation", None, {}, [], [])

    frame: Optional[pd.DataFrame] = None
    plan: Optional[Dict[str, Any]] = None
    result: Dict[str, Any] = {}
    applied: List[Dict[str, Any]] = []
    answer = ""
    supported = True
    source = ""

    try:
        if route.tier == SIMPLE and route.kind in METADATA_KINDS and not resolved.filters:
            fast = fast_answer(effective_question, route, dataset, None)
            if fast is not None:
                answer, plan, result, supported = fast.reply, fast.plan, fast.result, fast.supported
                source = "deterministic"

        if not source:
            view = load_view(dataset)
            frame = view.frame
            timer.mark("dataset_loaded", cache_hit=view.cache_hit)

            if route.tier == SIMPLE and not resolved.filters:
                fast = fast_answer(effective_question, route, dataset, frame)
                if fast is not None:
                    answer, plan, result, supported = fast.reply, fast.plan, fast.result, fast.supported
                    source = "deterministic"
                    if route.kind in ("aggregate", "aggregate_range"):
                        timer.mark("pandas_execution")

            if not source and route.tier == MODERATE:
                local_plan = None
                try:
                    local_plan = validate_plan(
                        question_to_plan(effective_question, frame), frame, resolved.filters
                    )
                except AnalysisError:
                    pass
                if local_plan is not None and _confident_local_plan(effective_question, local_plan, frame):
                    if resolved.period_hint and local_plan["operation"] == "sum":
                        date_column = local_plan.get("date_column") or find_date_column(frame)
                        if date_column:
                            local_plan["operation"] = "period_compare"
                            local_plan["date_column"] = date_column
                            local_plan["granularity"] = (
                                "year" if "year" in resolved.period_hint
                                else "quarter" if "quarter" in resolved.period_hint
                                else "month"
                            )
                    plan = local_plan
                    result, applied = execute_plan(frame, plan)
                    timer.mark("pandas_execution")
                    answer = build_explanation(effective_question, plan, result, dataset, resolved.context_used)
                    source = "deterministic-local"
                else:
                    route = Route(COMPLEX, "gemini", "escalated")
                    tier_label = route.tier
                    timer.mark("question_routed", tier=route.tier, kind=route.kind, escalated=True)

            if not source and route.tier == COMPLEX:
                # The recall future has been running during routing above.
                if recall_future is not None:
                    try:
                        memories_used = recall_future.result() or []
                    except Exception:
                        memories_used = []
                    if memories_used:
                        memory_events.append({"type": "RECALL", "count_or_text": len(memories_used)})
                    recall_future = None
                prompt_memories = _relevant_memories(memories_used, dataset)
                memory_context = hindsight_memory.memory_note(prompt_memories)
                if memory_context:
                    memory_context += (
                        "\nThese memories were included only because they name this dataset "
                        "or its columns, or state a general preference. If a saved correction "
                        "conflicts with values in the uploaded file, flag the conflict openly."
                    )
                combined_context = "\n\n".join(
                    note for note in (_context_note(resolved), memory_context) if note
                )
                if prompt_memories:
                    shown_memories = prompt_memories

                plan, plan_source = build_plan(
                    effective_question, dataset, frame, combined_context
                )
                if plan_source == "gemini":
                    timer.mark("gemini_plan")
                if resolved.filters:
                    plan = validate_plan(plan, frame, resolved.filters)
                result, applied = execute_plan(frame, plan)
                timer.mark("pandas_execution")
                answer, answer_source = generate_answer(
                    effective_question, dataset, plan, result, applied, combined_context
                )
                if answer_source == "gemini":
                    timer.mark("response_generation")
                source = f"{plan_source}/{answer_source}"

    except PlanUnavailableError:
        supported = True
        plan = None
        result = {}
        answer = _conversational_reply(intent_service.Intent(CHITCHAT, "chat"), dataset, [])
        source = "conversational"

    except AnalysisError as exc:
        supported = False
        answer = (
            f"{exc} I can only answer questions grounded in this dataset's columns "
            "using counting, totals, averages, grouping, filtering, sorting, "
            "period analysis, duplicate checks and missing-value checks."
        )
        result = {}
        source = "validation"

    if source == "validation":
        shown_memories = []

    follow_ups = (
        follow_up_questions(effective_question, plan, result, dataset)
        if supported and plan else []
    )
    return respond(answer, supported, source, plan, result, applied, follow_ups)


def _scope_memory(question: str, dataset: Dict[str, Any]) -> tuple:
    """Label a statement so it only applies where it should."""
    import re

    statement = re.sub(
        r"^(please\s+)?(remember|note that|keep in mind|from now on|always)\s+",
        "", str(question or "").strip(), flags=re.IGNORECASE,
    ).strip().rstrip(".")
    lowered = str(question or "").lower()
    names = [name for name in _column_names(dataset) if name.lower() in lowered]
    if names or str(dataset.get("name") or "").lower() in lowered:
        label = ", ".join(names[:5]) if names else "see statement"
        return (
            f"For dataset '{dataset.get('name')}' (columns: {label}): {statement}",
            statement,
        )
    return f"General preference: {statement}", statement


async def answer_dataset_question_async(
    question: str,
    dataset_id: int,
    conversation_id: Optional[int] = None,
    use_memory: bool = True,
) -> Dict[str, Any]:
    """Async entry point used by the FastAPI route.

    Recall runs in parallel with routing/planning via asyncio.gather. The
    synchronous pipeline is offloaded to a worker thread so blocking SQLite and
    Pandas work never stalls the event loop.
    """
    intent = await asyncio.to_thread(intent_service.classify, question, None)
    needs_recall = use_memory and intent.name in (DATA_QUESTION, MEMORY_QUERY)

    if not needs_recall:
        return await asyncio.to_thread(
            answer_dataset_question, question, dataset_id, conversation_id, use_memory
        )

    memory_result: Future = Future()

    async def run_recall() -> None:
        try:
            memories = await asyncio.to_thread(hindsight_memory.recall, question)
        except Exception:
            memories = []
        if not memory_result.done():
            memory_result.set_result(memories)

    async def run_answer() -> Dict[str, Any]:
        return await asyncio.to_thread(
            answer_dataset_question,
            question,
            dataset_id,
            conversation_id,
            use_memory,
            memory_result,
        )

    _, response = await asyncio.gather(run_recall(), run_answer())
    return response
