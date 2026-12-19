# Vouch AI Agent — Enterprise Dashboard

A full-stack, dataset-grounded analytics application. Upload CSV files, profile and preview them, and ask natural-language questions answered with numbers computed by Pandas — not invented by the LLM.

The original accounts-payable agent (vendors, bills, memories, invoice checks) remains available and unchanged.

## Quick start

Run everything from the `vouch-agent` folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env        # then add your real API key to .env
python -m uvicorn main:app --port 8100 --reload
```

Open **http://localhost:8100/** in a browser. The frontend is served by FastAPI from `frontend/`, so no separate frontend server is required.

> `.env` holds the API key, is git-ignored, and is never read by the browser. The model is taken from `LLM_MODEL` and is never silently changed.

## What you can do

- **Overview** — real workspace metrics (datasets, records, columns, missing values), recent uploads, data-quality summary.
- **Datasets** — upload CSV, search, view the first 100 rows, inspect a full column profile, delete datasets.
- **AI Assistant** — pick a dataset, get suggested questions generated from its columns, ask follow-ups, and review verified supporting details (columns, filters, record counts).
- **Analysis History** — browse saved conversations, inspect answers, reopen them in the assistant.
- **Settings** — non-sensitive runtime configuration, service health and operating commands.

## Safety architecture

```
Question → FastAPI → Gemini (structured plan, real columns only)
         → Plan validation → Pandas execution (whitelisted operations)
         → Result verification → Gemini wording → Numeric guard → Answer
```

- Supported operations: count, sum, mean, min, max, group_by, filter, sort, duplicates, missing, describe, distinct, columns.
- No `eval()` or `exec()`. Model output never becomes executable code.
- Every number in an answer must exist in verified results; otherwise a deterministic, grounded fallback reply is used.
- Unknown columns or unsupported questions produce a clear "not in this dataset / not supported" answer.
- The agent never approves or pays invoices.

If Gemini is unavailable (timeout/auth/rate limit), analysis falls back to a deterministic local planner and reply, so the dashboard still answers grounded questions.

## Business & Accounting Copilot

Vouch AI behaves like a business analyst, not a generic chatbot:

- **Conversational context** — follow-ups such as "how much did the second vendor receive?", "show this vendor's transactions" and "compare them with the first vendor" resolve against the previous answer stored in the conversation. Genuinely ambiguous references produce a clarification request, never a guess.
- **Analytical depth** — controlled Pandas operations cover totals, averages, counts, groupings, ranking, filtering, sorting, period trends, month/quarter/year comparisons, vendor/category concentration, outlier detection and combined data-quality insights.
- **Professional explanations** — structured markdown with **Direct Answer**, **Key Findings**, **Business Explanation**, **Observation** and **Suggested Follow-up** where appropriate. Simple questions still get simple one-line answers.
- **Decision support** — concentration, trends and outlier thresholds are computed in Python and labelled as observations, never as confirmed causes or professional conclusions. No payment, approval or record change is ever initiated.
- **Financial trust** — currency is inferred from the data (INR by default); mixed currencies are flagged without conversion; missing values are excluded and disclosed, never treated as zero; unparseable dates are excluded and disclosed.

Follow-up suggestions are generated from the actual columns and values in each verified result. The assistant UI renders safe markdown (headings, lists, bold, tables) and shows the context used for follow-ups.

## Optional Hindsight memory

`hindsight_memory.py` adds an optional long-term memory layer using the official `hindsight-client` API (`Hindsight(base_url, api_key, timeout)`, `retain(bank_id, content, context, metadata)` and `recall(bank_id, query, budget, max_tokens)`; results are read from `response.results[].text`). One bank per business is selected with `HINDSIGHT_BANK_ID`.

- Set `HINDSIGHT_API_KEY` in `.env` to enable it. Leave it empty to disable; the app then behaves exactly as before.
- `HINDSIGHT_BASE_URL` defaults to `https://api.hindsight.ai` (set `http://localhost:8888` for a self-hosted server).
- Recall runs before Gemini and is injected as **"Relevant memory from past sessions"** into both the planning and explanation prompts. Recalled items are returned as `memories_used` and displayed under each assistant answer.
- After each chat turn and each upload, short row-free facts are retained (dataset columns, verified findings, user corrections/preferences). No raw CSV rows are ever stored in memory.
- Every failure (missing SDK, no key, network/auth error) is fail-soft: logged as a warning, never breaking chat or upload.

All numbers still come only from Pandas results; recalled text is context, not evidence.

The analytical engine consumes a `DatasetView` from `backend/data/source.py`; today it is backed by uploaded CSVs, but future Vouch database sources can be added without rewriting analysis or conversation code.

## Question routing & performance

Questions are routed before any LLM call:

- **SIMPLE** — record/column counts, column names, missing values, duplicates, unique values and basic aggregations. Answered from cached metadata or a cached DataFrame with a deterministic local reply. **No Gemini call.**
- **MODERATE** — filters, sorting and explicit groupings. Handled by a local parser plus controlled Pandas, also without Gemini.
- **COMPLEX** — genuinely ambiguous or nuanced questions. Only these use Gemini for planning and wording, with every number verified by Pandas.

Dataset metadata and loaded DataFrames are cached (bounded LRU), keyed by the SQLite path and the stored file's signature, and invalidated on upload/delete. Optional settings: `DATASET_CACHE_TTL` (120 s) and `DATASET_FRAME_CACHE_SIZE` (6 datasets).

Measured on a 5,000-row CSV (median wall time, stubbed LLM to avoid quota use):

| Question | Before | After | Gemini calls (before → after) |
| --- | --- | --- | --- |
| Record count | ~3,040 ms | ~17 ms | 2 → 0 |
| Column count | ~3,030 ms | ~15 ms | 2 → 0 |
| Missing values | ~3,030 ms | ~20 ms | 2 → 0 |
| Total amount | ~3,030 ms | ~24 ms | 2 → 0 |

Structured `chat.perf` log lines record request, metadata, routing, dataset load/cache, Gemini planning, Pandas execution, response generation and total duration. Questions and cell values are never logged.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness + dataset count |
| GET | `/settings` | Non-sensitive configuration |
| GET | `/stats` | Dashboard metrics |
| GET | `/datasets` | List datasets |
| POST | `/datasets/upload` | Upload CSV (`multipart/form-data`: `file`, optional `name`) |
| GET | `/datasets/{id}` | Dataset metadata |
| GET | `/datasets/{id}/preview?limit=100` | First 100 rows |
| GET | `/datasets/{id}/profile` | Column types, missing values, duplicates, suggestions |
| DELETE | `/datasets/{id}` | Delete metadata + stored CSV |
| POST | `/agent/chat` | `{"message": "..."}` for invoice agent, or add `dataset_id`/`conversation_id` for dataset analysis |
| GET | `/history` | Conversations |
| GET/DELETE | `/history/{id}` | Conversation detail / delete |
| GET | `/vendors`, `/bills` | Existing accounts-payable data |
| POST | `/memory`, GET | `/memory/{vendor}`, POST `/memory/reset/{vendor}` — vendor memories |

Errors return JSON `{"detail": "..."}` with meaningful status codes (400/404/422/429/500/502/503/504). Raw tracebacks and credentials are never returned.

## Optional `.env` settings

`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` are required. Optional: `LLM_CONNECT_TIMEOUT` (10), `LLM_READ_TIMEOUT` (120), `LLM_WRITE_TIMEOUT` (30), `LLM_POOL_TIMEOUT` (10), `LLM_MAX_RETRIES` (2), `LLM_RETRY_BASE_DELAY` (1.0), `LLM_TEMPERATURE` (0.2), `LLM_TRUST_ENV` (true), `MAX_UPLOAD_MB` (25). Set `LLM_TRUST_ENV=false` if corporate proxy variables cause timeouts.

## Testing (offline, no API quota used)

```powershell
python -m unittest test_dashboard test_offline
python -m unittest -v test_copilot test_performance test_hindsight
python -m compileall -q backend main.py agent.py db.py llm.py memory.py test_agent.py test_offline.py test_dashboard.py test_performance.py test_copilot.py frontend/js
```

Expected: **48 tests OK** for the requested command, **27 tests OK** for the copilot/performance suite (75 total). Uploaded CSVs and databases in tests are temporary; production `vouch_agent.db` is never modified. LLM responses are mocked or forced to time out.

For the original invoice-agent smoke test, start the server and run `python test_agent.py` (this makes live Gemini calls).

## Structure

```
backend/
  database/    additive SQLite schema, dataset + conversation/message CRUD
  routes/      dataset and history APIRouters
  data/        DatasetView source abstraction (CSV today, Vouch sources later)
  services/    CSV profiling, routing, fast paths, caches, perf timing,
               controlled analysis, conversation context, financial formatting,
               professional explanations, planner, guarded replies
  storage/     safe CSV file storage (uploads/ is git-ignored)
frontend/      static SPA served by FastAPI at /
llm.py         shared robust Gemini client (unchanged in this phase)
main.py        FastAPI app, error mapping, /stats, /settings, /agent/chat
```

`.env`, `vouch_agent.db` and `backend/storage/uploads/` are git-ignored. Existing vendors, bills and memories tables are preserved.

## Known limitations

- Chat does not create new bill records; it validates and explains only.
- Vendor lookup in the original agent is exact, case-insensitive name matching.
- The dashboard is a single-page app with hash routing; it is served by the same FastAPI process (no separate dev server).
- Live Gemini compatibility is confirmed only by your own API test; offline tests verify all local logic and failure handling.
