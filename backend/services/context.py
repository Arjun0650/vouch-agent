"""Conversational context resolution for follow-up questions.

Context comes only from previously persisted assistant results in the current
conversation. References are resolved locally (no Gemini call). When a
reference cannot be resolved from evidence, the agent asks for clarification
instead of inventing one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

_ORDINALS = {
    "first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4,
    "top": 0, "highest": 0, "best": 0,
    "lowest": -1, "last": -1, "worst": -1,
}
_EXPLICIT_ORDINALS = {"first", "second", "third", "fourth", "fifth"}
_NON_ENTITY_WORDS = {
    "month", "quarter", "year", "week", "day", "dataset", "data", "question",
    "record", "records", "column", "columns", "value", "values", "time",
}
_GROUP_NOUNS = (
    r"vendor|supplier|category|region|product|customer|client|item|"
    r"group|expense|department|division|brand|city|state"
)
_SUBJECTS = r"it|them|this|that|these|those|same|previous one|former|latter"


@dataclass
class ConversationContext:
    ranked_groups: List[Any] = field(default_factory=list)
    group_column: Optional[str] = None
    value_column: Optional[str] = None
    date_column: Optional[str] = None
    filters: List[Dict[str, Any]] = field(default_factory=list)
    last_topic: Optional[str] = None
    last_periods: List[str] = field(default_factory=list)
    has_history: bool = False


@dataclass
class ResolvedQuestion:
    text: str
    filters: List[Dict[str, Any]] = field(default_factory=list)
    focus: Optional[Any] = None
    comparison_values: List[Any] = field(default_factory=list)
    comparison_column: Optional[str] = None
    clarification: Optional[str] = None
    context_used: List[str] = field(default_factory=list)
    period_hint: Optional[str] = None


def build_context(messages: List[Dict[str, Any]]) -> ConversationContext:
    """Extract reusable facts from persisted assistant messages."""
    context = ConversationContext()
    assistants = [m for m in (messages or []) if m.get("role") == "assistant"]
    if not assistants:
        return context
    context.has_history = True

    for message in assistants:
        support = message.get("supporting") or {}
        plan = support.get("plan") or {}
        inner = support.get("supporting") or {}
        results = inner.get("results") or {}
        rows = results.get("rows") or []
        groups = [
            row.get("group") for row in rows
            if isinstance(row, dict) and "group" in row
        ]
        if groups:
            context.ranked_groups = groups
            context.group_column = (
                plan.get("group_column") or results.get("group_column")
                or context.group_column
            )
            context.value_column = (
                plan.get("value_column") or results.get("value_column")
                or context.value_column
            )
        periods = [
            str(row.get("period")) for row in rows
            if isinstance(row, dict) and row.get("period") is not None
        ]
        if periods:
            context.last_periods = periods
        if plan.get("date_column") or results.get("date_column"):
            context.date_column = plan.get("date_column") or results.get("date_column")
        filters = inner.get("filters") or []
        if filters:
            context.filters = filters
        if plan.get("operation"):
            context.last_topic = plan.get("operation")
    return context


def _stringify(value: Any) -> str:
    return str(value)


def resolve_question(
    question: str,
    context: ConversationContext,
    dataset: Optional[Dict[str, Any]] = None,
) -> ResolvedQuestion:
    """Rewrite references using context, or request clarification."""
    raw = (question or "").strip()
    q = raw.lower()
    resolved = ResolvedQuestion(text=raw, filters=[dict(f) for f in context.filters])

    period_match = re.search(
        r"\b(this|current|last|previous|prior)\s+(month|quarter|year|week)\b", q
    )
    if period_match:
        resolved.period_hint = f"{period_match.group(1)} {period_match.group(2)}"

    # "second vendor", "top category", "the lowest region" etc.
    ordinal = re.search(
        rf"\b({'|'.join(_ORDINALS)})\s+(?:highest|lowest)?\s*({_GROUP_NOUNS})?\b", q
    )
    if ordinal:
        _word = ordinal.group(1)
        _noun = ordinal.group(2)
        _tail = q[ordinal.end(): ordinal.end() + 12].strip().split()[:1]
        if (not _noun and _word not in _EXPLICIT_ORDINALS) or (
            not _noun and _tail and _tail[0] in _NON_ENTITY_WORDS
        ) or (not _noun and not _word in _EXPLICIT_ORDINALS and not context.ranked_groups):
            ordinal = None

    if ordinal and context.ranked_groups:
        word = ordinal.group(1)
        index = _ORDINALS.get(word)
        try:
            value = context.ranked_groups[index] if index is not None else None
        except IndexError:
            value = None
        if value is not None:
            noun = ordinal.group(2) or ""
            phrase = ordinal.group(0).strip()
            replacement = _stringify(value)
            if noun:
                replacement = f"{replacement} {noun}".strip()
            resolved.text = re.sub(
                re.escape(phrase), replacement, resolved.text, count=1, flags=re.IGNORECASE
            )
            resolved.focus = value
            resolved.context_used.append(
                f"Resolved '{phrase}' to {_stringify(value)} from the previous ranking"
            )
    elif ordinal and not context.ranked_groups:
        noun = ordinal.group(2) or "item"
        return ResolvedQuestion(
            text=raw,
            clarification=(
                f"I don't have a previous ranking of {noun} in this conversation. "
                f"Please tell me which {noun} you mean."
            ),
        )

    # "it", "them", "this vendor", "that category", "compare them with ..."
    subject = re.search(rf"\b({_SUBJECTS})\s*({_GROUP_NOUNS})?\b", q)
    if subject:
        _pronoun, _noun = subject.group(1), subject.group(2)
        _tail = q[subject.end(): subject.end() + 12].strip().split()[:1]
        if (not _noun and _pronoun in {"this", "that", "these", "those"}) or (
            not _noun and _tail and _tail[0] in _NON_ENTITY_WORDS
        ) or (not _noun and not context.has_history):
            subject = None

    if subject and not resolved.focus and context.ranked_groups:
        noun = subject.group(2) or ""
        candidate = context.ranked_groups[0]
        resolved.focus = candidate
        phrase = subject.group(0).strip()
        replacement = _stringify(candidate)
        if noun:
            replacement = f"{replacement} {noun}".strip()
        resolved.text = re.sub(
            re.escape(phrase), replacement, resolved.text, count=1, flags=re.IGNORECASE
        )
        resolved.context_used.append(
            f"Interpreted '{phrase}' as {_stringify(candidate)} from the previous answer"
        )

    if re.search(r"\bcompare\b", q) and context.ranked_groups:
        if "them" in q or "these" in q or "those" in q or "previous" in q:
            resolved.comparison_values = list(context.ranked_groups[:2])
        elif resolved.focus is not None and len(context.ranked_groups) >= 2:
            other = next(
                (value for value in context.ranked_groups if value != resolved.focus), None
            )
            resolved.comparison_values = (
                [resolved.focus, other] if other is not None else [resolved.focus]
            )
        if resolved.comparison_values:
            resolved.comparison_column = context.group_column

    # Attach the previously discussed entity as a filter when this question is
    # about that entity's own records.
    if resolved.focus is not None and context.group_column:
        about_entity = any(
            token in q
            for token in (
                "transaction", "transactions", "invoice", "invoices", "record",
                "records", "spend", "spent", "receive", "received", "paid",
                "payment", "payments", "how much", "total", "for this",
                "for that", "of this", "of that",
            )
        )
        if about_entity:
            resolved.filters.append(
                {"column": context.group_column, "operator": "eq", "value": resolved.focus}
            )
            resolved.context_used.append(
                f"Applied context filter: {context.group_column} = {_stringify(resolved.focus)}"
            )

    # A reference with no usable context is genuinely ambiguous.
    if subject and not context.ranked_groups and not context.filters:
        noun = subject.group(2) or "item"
        return ResolvedQuestion(
            text=raw,
            clarification=(
                f"I'm not sure what '{subject.group(1)}' refers to because there is no "
                f"previous {noun} in this conversation. Please name the {noun}."
            ),
        )

    return resolved
