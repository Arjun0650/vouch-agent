# Vouch AI — Integration API Contract (v1)

Version: `1.0.0`
For: Main Vouch Application (Codex / OpenCode Integration)

## 1. Authentication & Tenant/Portal Context
- **Header:** `Authorization: Bearer <HS256_JWT>` (enforced when `VOUCH_AUTH_ENABLED=true`).
- **Required JWT Claims:** `user_id` (or `sub`), `business_id`, `role`, `permissions` (`["ai:read", "ai:chat", "datasets:read", "datasets:write"]`), `portal` (`"business" | "company" | "ca" | "admin"`), `exp`.
- **Errors:** `401 Unauthorized` (missing/invalid/expired token), `403 Forbidden` (missing permission or consent).

## 2. Authoritative Data Retrieval (Main Vouch -> Vouch AI)
- Vouch AI calls `GET {VOUCH_API_BASE_URL}/api/v1/ai-data/{entity_type}` with `X-Business-Id: <business_id>` and `Authorization`.
- Supported `entity_type`: `sales_invoices`, `purchase_bills`, `vendors`, `customers`, `payments`, `expenses`, `bank_transactions`, `journals`, `general_ledger`, `trial_balance`, `profit_and_loss`, `balance_sheet`, `cash_flow`.

## 3. Chat & Contextual Intelligence
- `POST /agent/chat`
  - Request: `{ "message": string, "dataset_id": int | null, "conversation_id": int | null, "use_memory": bool, "consent_granted": bool }`
  - Response: `{ "reply": string, "intent": string, "extracted": object, "flags": string[], "memory_used": string[] }` (or dataset analysis payload).

## 4. Business Memory & Profile
- `GET /copilot/profile` -> `{ "business_id": string, "preferences": object }`
- `POST /copilot/profile` -> `{ "preferences": object }`
- `GET /memories` -> Hindsight memories list (fail-soft `[]`).
- `POST /memory`, `GET /memory/{vendor_name}`, `POST /memory/reset/{vendor_name}` -> Local AP vendor memory.

## 5. Alerts & Monitoring
- `POST /copilot/alerts/evaluate`
  - Request: `{ "overdue_bills": int, "cash_runway_days": float | null, "spend_change_pct": float | null }`
  - Response: `{ "business_id": string, "alerts": [{ "business_id", "severity", "category", "message" }] }`

## 6. Controlled Draft Actions
- `POST /copilot/actions/propose`
  - Request: `{ "action_type": "create_draft_bill | create_draft_invoice | create_draft_journal | create_draft_quotation | create_expenditure_request | extract_document_draft | transcribe_voice_draft | flag_for_review", "payload": object, "consent_granted": bool }`
  - Response: `{ "status": "draft_proposed", "business_id": string, "action_type": string, "requires_final_approval_in_vouch": true, "payload": object }`
  - **Rule:** Never auto-approves or executes payments (`400` for disallowed actions, `403` if `consent_granted` is `false`).

## 7. Usage & Error Handling
- `GET /copilot/usage` -> `{ "business_id": string, "portal": string, "used_today": int, "daily_limit": int }`
- Standard errors: `400` Bad Request, `401` Unauthorized, `403` Forbidden, `404` Not Found, `429` Quota/Rate Limit, `502`/`504` Upstream LLM error, `503` DB unavailable.
