# Vouch AI — Integration API Contract (v1)

Version: `1.5.0` (AI-19 authenticated transport & AI-20 Gemini readiness aligned)
For: Main Vouch Application (Codex / OpenCode Integration)
Companion Reconciliation: [CODEX_CONTRACT_RECONCILIATION.md](CODEX_CONTRACT_RECONCILIATION.md)
Batch 4E Spec: [BATCH4E_AI_CONTRACT.md](BATCH4E_AI_CONTRACT.md) (`backend/data/batch4e_contract.py`)
AI-18 Handoff: [AI18_INTEGRATION_HANDOFF.md](AI18_INTEGRATION_HANDOFF.md)
AI-19 Transport Handoff: [AI19_TRANSPORT_HANDOFF.md](AI19_TRANSPORT_HANDOFF.md)
AI-20 Gemini Readiness: [AI20_GEMINI_READINESS.md](AI20_GEMINI_READINESS.md)

> **Coordination Note:** Clearly distinguishes **Implemented AI endpoints** from
> **Proposed main Vouch endpoints**. Internal TypeScript adapters in the main
> repository are **not** assumed to be exposed as HTTP endpoints.

## 1. Authentication & Tenant/Portal Context
- **Header:** `Authorization: Bearer <JWT>` (enforced when `VOUCH_AUTH_ENABLED=true`).
- **Modes (`VOUCH_AUTH_MODE`):**
  - `hs256_dev` (local development / legacy tests only)
  - `jwks` (production target: `RS256`/`ES256` via trusted `VOUCH_JWKS_URL`, rejecting token-supplied `jku`/`x5u` URLs)
- **Required JWT Claims:** `user_id` (or `sub`), `business_id`, `role`, `permissions`, `portal` (`"business" | "company" | "ca" | "admin"`), `exp` (and `iss`, `aud`, `nbf` in JWKS mode).
- **Portal Capability Boundaries (`backend/services/portal.py`):**
  - `business`: financial guidance, project feasibility, cost estimation, customer payment reliability, draft actions.
  - `company`: budget/project monitoring, procurement intelligence, expenditure risk, financial performance, draft actions.
  - `ca`: authorized client insights, document completeness, compliance assistance, anomaly identification, draft actions.
  - `admin`: operational intelligence, AI usage metrics, service health, platform analytics (**no** unrestricted customer financial access).
- **Errors:** `401` Unauthorized, `403` Forbidden, `503` JWKS/identity unavailable.

## 2. Authoritative Data Retrieval — **PROPOSED (Main Vouch)**
- **Endpoint:** `GET {VOUCH_API_BASE_URL}/api/v1/ai-data/{entity_type}?limit=100&cursor=<optional>`
- **Supported `entity_type` (22):** `projects`, `customers`, `suppliers`, `vendors`, `invoices`, `sales_invoices`, `purchase_bills`, `expenses`, `payments`, `journals`, `general_ledger`, `trial_balance`, `profit_and_loss`, `balance_sheet`, `cash_flow`, `budgets`, `milestones`, `commitments`, `quotations`, `purchase_orders`, `expenditure_requests`, `bank_transactions`.
- **Snapshot Envelope:** `{ business_id, entity_type, records, as_of, is_stale, is_complete, page, next_cursor, total_available, unavailable_reason }`.
- **Monetary Rule:** Exact integer minor units (`amount_minor`). Partial/paginated/unavailable envelopes never report complete totals.

## 3. Scoped Consent Lifecycle — **IMPLEMENTED (Local SQLite; Main Vouch authority TBD)**
- **Scopes:** `memory`, `external_llm`, `background_job`, `document_processing`, `draft_action`.
- **Statuses:** `unknown`, `granted`, `revoked`, `expired`, `unavailable`.
- **Fail-Closed Rule:** Absence of a revocation record does **not** imply consent in strict scoped checks (`require_scoped_consent`). Revocation increments `revocation_epoch`, invalidating stale queued jobs.

## 4. Implemented AI Endpoints
- **Chat:** `POST /agent/chat`
- **Profile & Consent:** `GET /copilot/profile`, `POST /copilot/profile`, `GET /copilot/profile/revisions`, `POST /copilot/consent`
- **Project Estimates:** `GET /copilot/projects/estimates`, `POST /copilot/projects/estimates`
- **Alerts & Monitoring:** `POST /copilot/alerts/evaluate`, `GET /copilot/alerts`, `POST /copilot/alerts/{alert_id}/acknowledge`, `POST /copilot/alerts/{alert_id}/resolve`
- **Controlled Draft Actions:** `POST /copilot/actions/propose` (draft-only; never approves/executes payments)
- **Usage:** `GET /copilot/usage` (fail-closed `503` if quota store cannot be verified; `429` when exceeded)
- **Legacy AP & Datasets:** `/vendors`, `/bills`, `/memory*`, `/memories`, `/datasets/*`, `/history/*`, `/health`, `/settings`, `/stats`

## 5. Errors & Idempotency
- Standard HTTP codes: `400`, `401`, `403`, `404`, `429`, `502`/`504` (upstream LLM), `503` (DB/quota/consent/JWKS unavailable).
- Idempotency keys supported on usage events (`ai_usage_events`) and background jobs (`ai_jobs`).
