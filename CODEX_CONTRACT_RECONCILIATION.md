# Vouch AI <-> Main Vouch Contract Reconciliation (AI-17 / Batch 4E)

Version: `2.1.0-accepted-offline` (AI-18 Final)
Main Backend Checkpoint: `ff40c9ddcf3d0307d0efbf82487f3ce05b0f75ad`
Source of Truth: [BATCH4E_AI_CONTRACT.md](BATCH4E_AI_CONTRACT.md) & [batch4e_contract.json](batch4e_contract.json) (`fixtureSchemaVersion: "1.0.0"`)

## 1. Confirmed Wire Contract Status
| Area | Status | Details |
|---|---|---|
| `POST /api/ai/v2/financial-read` | **Implemented (AI client foundation, mocked)** | `backend/data/batch4e_contract.py` (`Batch4EFinancialClient`); no live HTTP listener yet. |
| `POST /api/ai/v1/drafts/prepare` | **Implemented (AI client foundation, mocked)** | `backend/data/batch4e_contract.py` (`Batch4EDraftClient`); no live repository installed yet (`503` when `requestId` requires persistence). |
| Resource aliases | **Aligned** | `vendors -> suppliers`, `sales_invoices -> invoices`; `purchase_bills` remains distinct; `bank_transactions` has no live source (`unavailable`). |
| Monetary precision | **Aligned** | Exact base-10 integer `*Paise` strings (arbitrary precision, >`2^53`); `null` preserved and blocks `completeResult`; no JSON numbers/floats/booleans. |
| Snapshot integrity | **Aligned** | Immutable `snapshotId` across pages, ordered unique `id`, `completeResult=false` per page on multi-page reads, `source_unverified` rejected for certification, max 10,000 rows, default 10s timeout, no auto-retry. |
| Consent authority | **Fail-closed (blocked)** | Main app authoritative consent endpoint not yet operational; `ensure_authoritative_consent_available` fails closed. |
| Authentication / JWKS | **Blocked (architecture owner)** | `iss`, `aud`, service identity, JWKS URL, and `cryptography` installation remain pending approval. |

## 2. Documented Discrepancies
1. ~~**`batch4e_contract.json` vs `BATCH4E_AI_CONTRACT.md`:** `draftExpected.body.data` omits `actionKind` and `reviewFlags`.~~ **RESOLVED in `ff40c9d`** (`actionKind: "project_estimate"`, `reviewFlags: ["verify_source"]`, 21 `resourceExamples` + `bank_transactions` `503` `unavailableResourceExamples`). Negative tests for malformed responses remain active.
2. **Legacy `vouch_adapter.py` vs Batch 4E:** Older `GET /api/v1/ai-data/{entity_type}` interface is retained solely for AI-13/14/15 test compatibility; new integration work targets `backend/data/batch4e_contract.py`.
3. **Consent fallback:** Local SQLite `ai_consent_records` must **not** substitute for main Vouch authoritative consent on live Batch 4E calls.
