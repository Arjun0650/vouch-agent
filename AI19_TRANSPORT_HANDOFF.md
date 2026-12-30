# Vouch AI — AI-19 Authenticated Transport Handoff

Baseline: `bb9f6ef` (canonical Batch 4E fixture `ff40c9d` accepted offline)
Module: [backend/data/authenticated_transport.py](backend/data/authenticated_transport.py)
Status: **Offline/mocked transport complete; live connectivity gated pending Codex Round 2 contract & approvals.**

---

## 1. Canonical Main-App Routes Wrapped
- `POST /api/ai/v2/financial-read` — all 22 `ExternalKind` values, exact integer `*Paise` strings, snapshot/cursor validation, freshness/completeness checks, `unavailable` handling, zero auto-retry, `499` cancellation, `504` timeout.
- `POST /api/ai/v1/drafts/prepare` — all 9 `DraftKind` values (`project_estimate`, `quotation`, `expenditure`, `document_extraction`, `communication`, `sales_invoice`, `purchase_bill`, `journal`, `voice_derived`), `Idempotency-Key` header propagation, strict `verify_source` review flags, zero autonomous posting/approval/payments/sending.

## 2. Headers Propagated
- `Authorization: Bearer <token>` (never logged or returned)
- `X-Request-Id`
- `X-Portal` (`business | company | ca | admin`)
- `X-Engagement-Id` (required for `ca` financial reads)
- `X-Consent-Epoch` (when provided)
- `Idempotency-Key` (for persistent draft handoff)

## 3. Fail-Closed Authorization, Consent & Quota Boundaries
- **Portal access:** `admin` is explicitly blocked (`403`) from customer financial reads; `ca` requires `engagement_id` (`403` when absent).
- **Authoritative consent:** Missing `consent_checker` raises `AuthoritativeConsentUnavailableError`; denied/revoked raises `403`. No cached consent fallback.
- **Authoritative quota:** Missing `quota_checker` fails closed (`503`); exceeded quota raises `429`. Vouch AI does **not** duplicate the main app's authoritative quota engine.

## 4. Persistence Readiness Summary
- **SQLite repository (`backend/database/repository.py`):** Durable local dev store (`ai_business_profiles`, `ai_profile_revisions`, `ai_project_estimates`, `ai_usage_quotas`, `ai_usage_events`, `ai_alerts`, `ai_jobs`, `ai_consent_records`).
- **PostgreSQL DDL (`backend/database/postgres_schema.sql`):** Review-only (not executed; requires approved driver `psycopg`/`asyncpg`, DBA review, and RLS policy activation).
- **Object store (`backend/storage/object_store.py`):** Local tenant-scoped store active; external S3 store guarded behind `RuntimeError`.
- **Job scheduler (`backend/services/proactive_jobs.py`):** Atomic lease/idempotency/cancel foundations ready; live scheduler intentionally inactive.

## 5. Exact Approval Requirements for First Live Local Integration
1. Codex supplies finalized Round 2 transport contract & synthetic fixture (including exact `iss`, `aud`, JWKS URL, `azp`/service identity, CA `engagement_id` claim).
2. Approve & install optional `cryptography` for live `RS256`/`ES256` JWKS signature verification.
3. Configure `VOUCH_API_BASE_URL`, `VOUCH_AUTH_ENABLED=true`, `VOUCH_AUTH_MODE=jwks`, `VOUCH_JWKS_URL`, `VOUCH_JWT_ISSUER`, `VOUCH_JWT_AUDIENCE`.
4. Wire live main-app authoritative consent & quota hooks into `AuthenticatedTransportConfig`.
5. Confirm persistent draft repository is active before sending `requestId` drafts requiring storage.
