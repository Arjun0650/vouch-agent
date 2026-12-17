"""Intent classification, invoice validation and memory-aware replies.

Financial calculations are always performed here in Python. The LLM is only
used to classify/extract input and to word a short reply from facts that this
module has already verified. The agent never approves or pays an invoice.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import db
from llm import LLMError, call_llm
from memory import recall_memory, save_memory

CLASSIFY_SYSTEM_PROMPT = """You are an AI accounts-payable assistant for Vouch, an Indian business finance app.
Classify the user's message into one of three intents: "invoice", "correction", or "other".

Return ONLY valid JSON with no extra commentary. Use this exact schema:
{
  "intent": "invoice" | "correction" | "other",
  "vendor_name": string or null,
  "gstin": string or null,
  "invoice_no": string or null,
  "invoice_date": string or null,
  "taxable_amount": number or null,
  "tax_rate": number or null,
  "tax_amount": number or null,
  "total": number or null,
  "correction_text": string or null
}

Rules:
- For "invoice": extract vendor_name, gstin, invoice_no, invoice_date (if present),
  taxable_amount, tax_rate (a percentage number such as 18, NOT 0.18),
  tax_amount, and total.
- For "correction": the user is teaching you a rule, preference, or past mistake
  for a vendor. Extract vendor_name (if clear) and correction_text (a clean,
  concise one-sentence summary of the rule/correction).
- For "other": set all extracted fields to null.
- Do NOT calculate anything and do NOT decide whether amounts are correct.
  Only copy values that appear in the user's message. Use null when unknown.
"""

REPLY_SYSTEM_PROMPT = """You are an AI accounts-payable assistant for Vouch, an Indian business finance app.
Write a short, clear reply based strictly on the invoice data and verification
flags supplied to you.

Rules:
- Do NOT perform your own arithmetic. Do NOT re-check or override the supplied
  verification flags. Trust them; they were computed by the application.
- Never approve or pay any bill.
- You may only offer to create a draft bill after the user explicitly confirms.
- If there are flags, highlight them clearly.
- Keep the response concise (2-4 sentences)."""

OTHER_SYSTEM_PROMPT = (
    "You are Vouch's AI accounts-payable assistant. Answer briefly (1-2 sentences) "
    "and mention that you can check vendor invoices for GST/math issues and "
    "remember vendor-specific rules. Never approve or pay invoices."
)


def _parse_json_response(raw: str) -> Optional[Dict[str, Any]]:
    """Strip markdown code fences if present and parse JSON safely."""
    cleaned = (raw or "").strip()
    fence_match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


def _to_float(val: Any) -> Optional[float]:
    """Coerce LLM-provided amounts to float, tolerating currency formatting."""
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^0-9.\-]", "", str(val))
    if not cleaned or cleaned in {"-", ".", "-."}:
        return None
    try:
        return float(cleaned)
    except (TypeError, ValueError):
        return None


def _normalise_tax_rate(tax_rate: float, taxable: Optional[float], tax_amount: Optional[float]) -> float:
    """Interpret a rate as a percentage, unless the value is clearly a fraction.

    The prompt asks for a percentage (18, not 0.18). Some models still emit
    0.18. We only reinterpret it when the fractional reading matches the
    invoice's tax amount and the percentage reading clearly does not, so a
    legitimate 1% rate is never silently turned into 100%.
    """
    if tax_rate > 0 and tax_rate <= 1 and taxable is not None and tax_amount is not None:
        as_fraction = abs(taxable * tax_rate - tax_amount)
        as_percent = abs(taxable * tax_rate / 100.0 - tax_amount)
        if as_fraction <= 1.0 and as_percent > 1.0:
            return tax_rate * 100.0
    return tax_rate


def _run_invoice_checks(
    extracted: Dict[str, Any],
    vendor: Optional[Dict[str, Any]],
    memories: List[str],
) -> List[str]:
    """All financial validation is done here, in Python."""
    flags: List[str] = []

    gstin = str(extracted.get("gstin") or "").strip().upper()
    if vendor is None:
        flags.append(
            f"Vendor '{extracted.get('vendor_name')}' was not found in the vendor master."
        )
    elif gstin and vendor.get("gstin") and gstin != str(vendor["gstin"]).strip().upper():
        flags.append(
            f"GSTIN mismatch: invoice has {gstin}, "
            f"registered GSTIN is {vendor['gstin']}."
        )

    taxable = _to_float(extracted.get("taxable_amount"))
    tax_rate = _to_float(extracted.get("tax_rate"))
    tax_amount = _to_float(extracted.get("tax_amount"))
    total = _to_float(extracted.get("total"))

    if tax_rate is not None:
        tax_rate = _normalise_tax_rate(tax_rate, taxable, tax_amount)

    # A rounding difference of up to Rs 1 is allowed.
    tolerance = 1.0 + 1e-9
    if taxable is not None and tax_rate is not None and tax_amount is not None:
        expected_tax = taxable * tax_rate / 100.0
        if abs(tax_amount - expected_tax) > tolerance:
            flags.append(
                f"Tax amount mismatch: invoice has Rs {tax_amount:.2f}, "
                f"expected Rs {expected_tax:.2f} ({tax_rate:g}% of Rs {taxable:.2f})."
            )

    if taxable is not None and tax_amount is not None and total is not None:
        expected_total = taxable + tax_amount
        if abs(total - expected_total) > tolerance:
            flags.append(
                f"Total mismatch: invoice has Rs {total:.2f}, "
                f"expected Rs {expected_total:.2f} (taxable + tax)."
            )

    for mem in memories:
        flags.append(f"Previously noted for this vendor: {mem}. Please verify.")

    return flags


def _build_fallback_reply(
    extracted: Dict[str, Any], vendor_name: str, flags: List[str]
) -> str:
    """Deterministic reply used when the wording LLM is unavailable."""
    if flags:
        lines = ["I found the following issues with this invoice:"]
        lines.extend(f"- {flag}" for flag in flags)
        lines.append("Please review before I create a draft bill; nothing has been approved or paid.")
        return "\n".join(lines)

    total = _to_float(extracted.get("total"))
    amount = f"Rs {total:.2f}" if total is not None else "the stated total"
    return (
        f"I checked the invoice from {vendor_name or 'the vendor'} ({amount}): "
        "the GST and total calculations match the registered details. "
        "I have not approved or paid anything. Confirm if you'd like a draft bill created."
    )


def _worded_reply(system_prompt: str, user_prompt: str, operation: str, fallback: str) -> str:
    """Ask the LLM to word a reply, but never fail the whole request if it cannot."""
    try:
        reply = call_llm(system_prompt, user_prompt, operation=operation)
    except LLMError:
        return fallback
    return reply.strip() or fallback


def handle_chat(message: str) -> Dict[str, Any]:
    """Classify a message and route it to invoice, correction or other handling."""
    raw_classification = call_llm(
        CLASSIFY_SYSTEM_PROMPT, message, operation="classify"
    )
    parsed = _parse_json_response(raw_classification)

    if parsed is None:
        return {
            "reply": "Sorry, I couldn't parse that clearly. Could you rephrase your invoice details or correction?",
            "intent": "other",
            "extracted": {},
            "flags": [],
            "memory_used": [],
        }

    intent = parsed.get("intent", "other")
    if intent not in ("invoice", "correction", "other"):
        intent = "other"

    if intent == "invoice":
        vendor_name = str(parsed.get("vendor_name") or "").strip()
        vendor = db.get_vendor_by_name(vendor_name) if vendor_name else None
        memories = (
            recall_memory(vendor["name"] if vendor else vendor_name)
            if vendor_name
            else []
        )

        flags = _run_invoice_checks(parsed, vendor, memories)
        resolved_vendor = vendor["name"] if vendor else (vendor_name or "the vendor")

        summary_prompt = (
            f"User message: {message}\n"
            f"Extracted invoice: {json.dumps(parsed)}\n"
            f"Verified vendor: {resolved_vendor}\n"
            f"Verification flags (computed by the application): {json.dumps(flags)}"
        )
        fallback = _build_fallback_reply(parsed, resolved_vendor, flags)
        reply = _worded_reply(
            REPLY_SYSTEM_PROMPT, summary_prompt, operation="reply", fallback=fallback
        )

        return {
            "reply": reply,
            "intent": "invoice",
            "extracted": parsed,
            "flags": flags,
            "memory_used": memories,
        }

    if intent == "correction":
        vendor_name = str(parsed.get("vendor_name") or "").strip()
        correction_text = str(parsed.get("correction_text") or "").strip()

        if not vendor_name:
            return {
                "reply": "Which vendor does this correction apply to?",
                "intent": "correction",
                "extracted": parsed,
                "flags": [],
                "memory_used": [],
            }

        vendor = db.get_vendor_by_name(vendor_name)
        if not vendor:
            return {
                "reply": (
                    f"I couldn't find a vendor named '{vendor_name}'. "
                    "Which registered vendor should I save this for?"
                ),
                "intent": "correction",
                "extracted": parsed,
                "flags": [],
                "memory_used": [],
            }

        if not correction_text:
            correction_text = message.strip()

        saved = save_memory(vendor["name"], correction_text)
        if saved:
            reply = f"Got it. Saved for {vendor['name']}: \"{correction_text}\""
        else:
            reply = f"I already have that noted for {vendor['name']}: \"{correction_text}\""
        return {
            "reply": reply,
            "intent": "correction",
            "extracted": parsed,
            "flags": [],
            "memory_used": [correction_text],
        }

    fallback = (
        "I'm Vouch's accounts-payable assistant. I can check invoices for GST and "
        "math issues and remember vendor-specific rules. I never approve or pay bills."
    )
    reply = _worded_reply(OTHER_SYSTEM_PROMPT, message, operation="other", fallback=fallback)
    return {
        "reply": reply,
        "intent": "other",
        "extracted": {},
        "flags": [],
        "memory_used": [],
    }
