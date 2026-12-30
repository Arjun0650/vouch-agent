# Vouch AI — AI-18 Integration Handoff & Readiness Report

Baseline Checkpoint: `1c50ffe` (`AI-17: complete Batch 4E contract compatibility`)
Status: **Offline intelligence, routing & Cortex Lock foundations verified; live integration blocked on Codex/OpenCode & architecture-owner approvals.**

---

## 1. Contract Compatibility & Reconciliation
- **Authoritative Spec:** [BATCH4E_AI_CONTRACT.md](BATCH4E_AI_CONTRACT.md) & [batch4e_contract.json](batch4e_contract.json)
- **Implementation:** [backend/data/batch4e_contract.py](backend/data/batch4e_contract.py) (preserved intact from `1c50ffe`)
- **22 ExternalKind mappings:** Verified (`vendors -> suppliers`, `sales_invoices -> invoices`; `purchase_bills` distinct; `bank_transactions` unavailable without live source; `period` required on 5 report kinds and forbidden on the other 17).
- **Monetary precision:** Strict base-10 integer `*Paise` strings (arbitrary precision, >`2^53`); `null` preserved and blocks `completeResult`; no JSON numbers/floats/booleans.
- **Unresolved discrepancy (preserved, not weakened):** `batch4e_contract.json`'s `draftExpected.body.data` omits `actionKind` and `reviewFlags` (including `"verify_source"`), while `BATCH4E_AI_CONTRACT.md` requires both. Strict validator rejects the malformed fixture until Codex supplies the corrected fixture.

---

## 2. Capability & Requirement Reconciliation

| Capability | Status | Module |
|---|---|---|
| Durable business profiles, facts, revisions, staleness | **Implemented & tested (SQLite)** | `backend/services/business_profile.py` |
| Historical project estimates (exact minor units) | **Implemented & tested (SQLite)** | `backend/services/business_profile.py`, `intelligence.py` |
| Break-even, working capital, profitability & milestones | **Implemented & tested (AI-18)** | `backend/services/intelligence.py` |
| Customer payment reliability & concentration | **Implemented & tested** | `backend/services/intelligence.py` |
| Contextual draft communications | **Implemented & tested (draft-only)** | `backend/services/intelligence.py`, `actions.py` |
| Monitoring, alerts, dedup, ack/resolve & job leases | **Implemented & tested (scheduler inactive)** | `backend/services/monitoring.py`, `proactive_jobs.py` |
| Repository abstraction & PostgreSQL DDL | **Implemented (SQLite) / Review-only (PG)** | `backend/database/repository.py`, `postgres_schema.sql` |
| Batch 4E V2 financial-read & V1 draft-prepare clients | **Implemented (mocked transport)** | `backend/data/batch4e_contract.py` |
| Gemini-first provider-neutral model router | **Implemented & tested (AI-18, mocked)** | `backend/services/model_router.py` |
| Controlled document & voice draft interfaces | **Implemented & tested (mocked)** | `backend/services/processing.py` |

---

## 3. Model Routing & Readiness Matrix (Gemini-First)

| Tier / Role | Provider | Default Model | Timeout | Retries | Status |
|---|---|---|---:|---:|---|
| `simple` (fast-path math/schema) | `local` | `pandas-deterministic` | 5s | 0 | **Active (offline)** |
| `lightweight` / `background` / `moderate` | `gemini` | `gemini-2.5-flash-lite` | 15s | 2 | **Ready (mocked)** |
| `complex` (primary reasoning & chat) | `gemini` | `gemini-2.5-flash` | 30s | 2 | **Ready (mocked)** |
| `embedding` (contextual retrieval) | `gemini` | `gemini-embedding-001` | 10s | 1 | **Ready (mocked)** |
| `gemini_live` | `gemini_live` | `gemini-live-preview` | 30s | 1 | **Gated (`available=False`)** |
| `gemma` | `gemma` | `gemma-3-27b-it` | 30s | 1 | **Gated (`available=False`)** |
| `claude` | `claude` | `claude-sonnet-4` | 30s | 1 | **Gated (`available=False`)** |
| `bedrock` | `bedrock` | `amazon.nova-pro-v1:0` | 30s | 1 | **Gated (`available=False`)** |

- Failure classification distinguishes `timeout` (retryable), `rate_limit` (retryable), `auth_error` (non-retryable), `invalid_request` (non-retryable), and `provider_error` (retryable) without exposing credentials or raw error bodies.
- Live models remain **disabled** until explicitly configured and approved.

---

## 4. Cortex Lock Integration Readiness Checklist
- **JWT/JWKS auth (`backend/auth.py`):** Asymmetric `RS256`/`ES256` verifier ready; `jku`/`x5u` rejected; `HS256` restricted to `hs256_dev`. Pending `cryptography` install and main Vouch JWKS config.
- **Tenant & portal isolation (`backend/services/portal.py`):** `business`, `company`, `ca`, `admin` strictly scoped; `admin` explicitly excluded from unrestricted customer financial access.
- **Authoritative consent & revocation epochs (`backend/services/consent.py`):** `unknown | granted | revoked | expired | unavailable` across 5 scopes; absence of revocation does not imply consent; revocation invalidates stale queued jobs; fails closed (`503`) when unavailable.
- **Quotas (`backend/services/usage.py`):** Atomic SQLite tracking (`BEGIN IMMEDIATE`) with idempotency & fail-closed `503`. Main Vouch remains the future authoritative entitlement owner.
- **Draft-only boundaries (`backend/services/actions.py`):** AI never posts transactions, approves requests, transfers funds, or sends external communications.

---

## 5. Exact Dependencies Required from Codex & OpenCode

### From Codex (Main Vouch Backend)
1. Corrected `batch4e_contract.json` including `actionKind` and `reviewFlags` (with `"verify_source"`) in `draftExpected.body.data`.
2. Live HTTP listener implementations for `POST /api/ai/v2/financial-read` and `POST /api/ai/v1/drafts/prepare`.
3. Identity signing contract: JWKS URL, `iss`, `aud`, `RS256`/`ES256`, claim names (`sub`, `azp`, `business_id`, `portal`, `permissions`, CA `engagement_id`).
4. Authoritative consent check/revocation contract (`scope`, `version`, `revocation_epoch`, `expires_at`).
5. Persistent draft repository backing `requestId` idempotency (`503` until installed).
6. Authoritative source for `bank_transactions` (currently unavailable) and replacement for `source_unverified` projections.

### From OpenCode (Main Vouch Frontend)
1. Portal-aware request headers & UI entry points for all 4 portals (`business`, `company`, `ca`, `admin`).
2. Consent prompt & revocation UX mapped to the 5 scopes.
3. Human-review & confirmation UI for all draft actions (`verify_source`, `verify_amounts`, `verify_tax`, `verify_counterparty`).
4. Stale/bounded/unavailable snapshot banners preventing users from mistaking partial results for complete totals.
