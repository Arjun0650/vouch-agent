# Vouch AI <-> Main Vouch Contract Reconciliation (for Codex)

Version: `1.2.0` (AI-14)
Status: **Draft — requires Codex confirmation before wiring live HTTP traffic.**

> **Important:** Nothing below assumes main Vouch internal TypeScript adapters or
> a JWKS endpoint already exist as HTTP services.

## 1. Confirmed vs Unconfirmed Items

| Area | Status | Notes |
|---|---|---|
| Vouch AI local endpoints (`/agent/chat`, `/copilot/*`, `/datasets/*`, `/history/*`, `/vendors`, `/bills`, `/memory*`) | **Implemented (AI repo)** | FastAPI service in `main.py` and `backend/routes/*.py`. |
| Authoritative Vouch read API (`GET /api/v1/ai-data/{entity_type}`) | **Proposed (unconfirmed)** | Client ready in `backend/data/vouch_adapter.py`; fails closed until `VOUCH_API_BASE_URL` is configured. |
| Asymmetric JWT (`RS256`/`ES256`) + JWKS (`/.well-known/jwks.json`) | **Proposed (unconfirmed)** | Verifier ready in `backend/auth.py` with `jku`/`x5u` rejection, bounded cache, and key rotation; requires optional `cryptography` pkg + final JWK handler once JWKS contract is confirmed. |
| Authoritative consent ownership | **Unconfirmed** | Local SQLite `ai_consent_records` supports `unknown|granted|revoked|expired|unavailable` + `revocation_epoch`; confirm whether main Vouch will be the authoritative consent API. |
| Controlled draft-action handoff endpoint | **Proposed (unconfirmed)** | AI emits `{status: "draft_proposed", requires_final_approval_in_vouch: true, payload}` only; never approves/executes payments. |
| Minor-unit field naming (`amount_minor` vs `total_paise`) | **Unconfirmed** | AI expects exact integer minor units (`MoneyValue`); floats/booleans rejected. |
| Pagination & snapshot semantics (`as_of`, `is_stale`, `is_complete`, `next_cursor`, `unavailable_reason`) | **Proposed (unconfirmed)** | AI refuses to sum incomplete/paginated responses as full totals (`safe_sum_minor_units`). |

## 2. Decisions Requested from Codex
1. Final HTTP base URL and route paths for the 22 entity types in `API_CONTRACT_V1.md`.
2. Identity signing strategy (RS256/ES256 JWKS URL, `iss`, `aud`, claim names).
3. Authoritative consent check endpoint (or signed consent claim / webhook revocation epoch).
4. Draft-action submission endpoint and `Idempotency-Key` semantics.
5. Exact minor-unit monetary field names and ISO-4217 currency conventions.
