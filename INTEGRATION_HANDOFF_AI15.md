# Vouch AI — AI-15 Integration Handoff & Runtime Readiness Runbook

Status: **Offline acceptance complete; live integration pending Codex/OpenCode confirmation and approved infrastructure.**

---

## 1. Dependency Review (Do Not Auto-Install)

| Package | Status | Purpose | Approval Needed |
|---|---|---|---|
| `fastapi`, `uvicorn[standard]`, `pydantic`, `httpx`, `python-dotenv`, `pandas>=2.0`, `python-multipart`, `hindsight-client` | Installed in `.venv` (`Python 3.15.3`) | Core runtime | Already installed |
| `cryptography` | **Missing (optional)** | Real RS256/ES256 JWK signature verification | Yes — required before enabling `VOUCH_AUTH_MODE=jwks` |
| `psycopg` (or `asyncpg`) | **Missing (optional)** | PostgreSQL repository backend | Yes — required before enabling `VOUCH_DB_BACKEND=postgres` |
| `boto3` | **Missing (optional)** | S3-compatible object storage | Yes — required before enabling non-local `VOUCH_OBJECT_STORE` |
| `httpx2` | **Missing (optional)** | Silences Starlette `TestClient` deprecation warning | Optional |

> **Runtime Note:** `.venv` runs `Python 3.15.3`. Target a standard LTS runtime (`Python 3.11`–`3.13`) for production container images.

---

## 2. Environment Variable Matrix (No Secrets Included)

| Variable | Mode | Notes |
|---|---|---|
| `VOUCH_AUTH_ENABLED` | `true` (prod) / `false` (local) | Enforces JWT auth on protected endpoints |
| `VOUCH_AUTH_MODE` | `jwks` (prod) / `hs256_dev` (dev) | Selects asymmetric JWKS vs HS256 dev mode |
| `VOUCH_JWT_SECRET` | Dev only | HS256 secret (do not share in prod) |
| `VOUCH_JWKS_URL` | Prod target | Trusted HTTPS JWKS endpoint from main Vouch |
| `VOUCH_JWT_ISSUER`, `VOUCH_JWT_AUDIENCE` | Prod target | Expected `iss` and `aud` claims |
| `VOUCH_DB_BACKEND` | `sqlite` (current) / `postgres` (future) | Fails closed for unactivated backends |
| `VOUCH_OBJECT_STORE` | `local` (current) | Fails closed for unactivated providers |
| `VOUCH_API_BASE_URL` | Integration | Main Vouch API base URL (fails closed when unset) |
| `VOUCH_DAILY_LLM_QUOTA` | All | Per-(business, portal, UTC day) quota limit |
| `VOUCH_ALLOWED_ORIGINS` | All | Comma-separated portal origins for CORS |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | All | OpenAI-compatible / Gemini endpoint config |
| `HINDSIGHT_API_KEY`, `HINDSIGHT_BASE_URL`, `HINDSIGHT_BANK_ID` | Optional | Fail-soft long-term memory |

---

## 3. Migration Preparation (Review-Only — Do Not Execute Without Approval)

### Local SQLite (`vouch_agent.db`) Upgrade Runbook
1. Stop running Uvicorn instance.
2. Back up `vouch_agent.db` (e.g., `Copy-Item vouch_agent.db vouch_agent.db.bak`).
3. Confirm approval for additive `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ADD COLUMN` changes in `backend/database/schema.py` (`SCHEMA_VERSION = 1.2.0`).
4. Start server; verify `GET /health` returns `status: ok`.

### Production PostgreSQL Migration Runbook
1. Review [backend/database/postgres_schema.sql](backend/database/postgres_schema.sql) with DBA (all monetary fields use exact `BIGINT` minor units).
2. Provision least-privilege DB role and enable RLS policies binding `app.current_business_id` per transaction.
3. Run migration inside a staging clone first; verify constraints, indexes, and cross-tenant RLS isolation.
4. Rollback plan: revert application version to previous SQLite/prior schema tag and drop only newly added `ai_*` tables if empty/unused (never touch authoritative accounting ledger tables).

---

## 4. Go / No-Go Criteria for Live Integration
- [ ] Codex confirms exact `/api/v1/ai-data/{entity_type}` HTTP routes & envelope schema.
- [ ] Codex confirms JWKS URL, `RS256`/`ES256` algorithm, `iss`, `aud`, and `business_id` claims.
- [ ] Optional `cryptography` approved & installed; JWK signature handler wired and tested.
- [ ] Authoritative consent owner confirmed (main Vouch vs local `ai_consent_records`).
- [ ] Draft-action handoff endpoint & `Idempotency-Key` contract agreed.
- [ ] PostgreSQL & object storage provisioned and approved.
