# Vouch AI — AI-20 Gemini Integration Readiness

Module: [backend/services/gemini_adapters.py](backend/services/gemini_adapters.py)
Router: [backend/services/model_router.py](backend/services/model_router.py)
Status: **Offline/mocked adapter readiness complete; live provider activation remains gated until approved.**

---

## 1. Configurable Gemini Model Roles (Server-Only Credentials)

| Adapter | Env Var | Default Model ID | Timeout | Max Retries | Use Case |
|---|---|---|---:|---:|---|
| `GeminiFlashLiteAdapter` | `GEMINI_FLASH_LITE_MODEL` | `gemini-2.5-flash-lite` | 15s | 2 | Lightweight/background classification & extraction |
| `GeminiFlashAdapter` | `GEMINI_FLASH_MODEL` | `gemini-2.5-flash` | 30s | 2 | Primary reasoning, structured JSON output, streaming foundation |
| `GeminiEmbeddingAdapter` | `GEMINI_EMBED_MODEL` | `gemini-embedding-001` | 10s | 1 | Permitted contextual retrieval embeddings |

Optional future providers (**inactive & gated**): `claude`, `bedrock`, `gemini_live`, `gemma`.

## 2. Environment Variables (No Secrets Included)
- `GEMINI_API_KEY` — server-only credential (never logged, returned, or embedded in prompts/responses).
- `GEMINI_TIER` — `paid` (default) or `free`. **When `GEMINI_TIER=free`, sending payloads with `contains_financial_data=True` raises `FreeTierDataPolicyError` immediately.**
- `GEMINI_FLASH_LITE_MODEL`, `GEMINI_FLASH_MODEL`, `GEMINI_EMBED_MODEL` — configurable model identifiers (no permanently hardcoded version locks).

## 3. Safeguards & Capabilities Implemented
- **Consent-sensitive filtering:** Every call runs `redact_sensitive_text(...)` (strips PAN/card-like numbers and secret assignments, enforces context caps) and checks `external_llm` scoped consent when enabled.
- **Deterministic financial routing:** Simple math/aggregations remain strictly on local Python/Pandas (`select_model("simple")` -> `local/pandas-deterministic`, zero LLM calls).
- **Cost & token estimation:** `estimate_tokens` + `estimate_cost_usd` using indicative per-1M token rates (`INDICATIVE_PRICE_PER_1M`).
- **Cancellation, timeouts & error classification:** Explicit `cancelled` state, bounded retries on retryable errors (`timeout`, `rate_limit`, `provider_error`), immediate stop on non-retryable errors (`auth_error`, `invalid_request`).
- **Streaming foundation:** `GeminiFlashAdapter.stream(...)` consumes injected chunk iterables and computes token/cost estimates offline.

## 4. Approval Gate for First Live Provider Test
1. Confirm paid-tier `GEMINI_TIER=paid` billing & data-retention terms before transmitting any real customer financial data.
2. Provide server-only `GEMINI_API_KEY` via secret manager / local `.env` (never committed).
3. Wire live HTTPS Gemini transport behind `require_consent=True` and main-app quota checks.
4. Run synthetic benchmark suite before enabling optional `gemini_live`, `gemma`, `claude`, or `bedrock`.
