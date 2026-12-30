# AI-17 Integration Handoff — Batch 4E Compatibility

## Status

AI-side compatibility code is implemented in backend/data/batch4e_contract.py and is exercised with synthetic fixture data and mocked HTTP transport only. This does not prove that the corresponding main Vouch HTTP routes are deployed or reachable. The internal TypeScript financial adapter is not itself an HTTP endpoint.

The canonical contract input used here is the Batch 4E V2 financial-read and V1 draft-prepare contract. The AI workspace is based on 0b176d4; it is newer than the previously cited f11d332 checkpoint.

## Financial reads

Client: Batch4EFinancialClient.read_page and fetch_all_pages.

Proposed HTTP request:

    POST /api/ai/v2/financial-read
    Content-Type: application/json

    {"version":"v2","kind":"projects","limit":50}

Optional period has exactly { "from": "YYYY-MM-DD", "to": "YYYY-MM-DD" }. A continuation cursor has exactly { "snapshotId": "...", "offset": 50 }. Offsets are positive integers. The wire request does not contain a client-supplied business identifier; response business identity is checked against the host-provided expected_business_id when supplied.

Successful response envelope:

    {
      "version": "v2",
      "state": "ready",
      "requestedKind": "projects",
      "metadata": {
        "snapshotId": "synthetic-snapshot",
        "businessId": "synthetic-business",
        "kind": "projects",
        "asOf": "2026-01-01T00:00:00Z",
        "observedAt": "2026-01-01T00:00:01Z",
        "sourceRef": "synthetic",
        "currency": "INR",
        "immutable": true,
        "coverage": "complete",
        "sourceCount": 1
      },
      "rows": [{"id":"project-1","name":"Synthetic project","status":"active"}],
      "nextCursor": null,
      "completeResult": true
    }

The period metadata member is present only for report kinds. Report requests require a period. Freshness is assessed against the caller’s now_ms and max_age_ms; without those inputs the aggregated result is not certified complete. A multi-page aggregation requires one unchanged snapshot and metadata identity, contiguous offsets, unique row IDs, and the reported row count. Stale, bounded, unavailable, unverified-source, missing-page, and monetary-null results do not become complete totals.

All 22 external resource names and row fields:

| Wire kind | Row fields after id | Notes |
|---|---|---|
| projects | name, status | |
| customers | name | |
| suppliers | name | Canonical supplier resource |
| vendors | name | Alias for suppliers |
| invoices | number, date, dueDate, customerId, status, totalPaise, outstandingPaise | |
| sales_invoices | Same as invoices | Alias for invoices |
| purchase_bills | number, date, dueDate, supplierId, status, totalPaise, outstandingPaise | Distinct from sales invoices |
| expenses | date, status, amountPaise, journalId | |
| payments | direction, date, amountPaise, voidedAt | |
| journals | number, date, status, sourceType, reversalOf | |
| general_ledger | entryId, accountId, date, description, debitPaise, creditPaise | |
| trial_balance | accountId, code, name, accountType, debitPaise, creditPaise, balancePaise | |
| profit_and_loss | accountId, name, category, amountPaise | Report period required |
| balance_sheet | accountId, name, category, amountPaise | Report period required |
| cash_flow | category, name, amountPaise | Report period required |
| budgets | projectId, category, amountPaise | |
| milestones | projectId, title, status, dueDate, amountPaise | |
| commitments | projectId, status, amountPaise | |
| quotations | projectId, number, status, contractPaise, estimatedCostPaise | |
| purchase_orders | projectId, number, status, totalPaise, currency | Currency must be INR |
| expenditure_requests | number, projectId, categoryAccountId, status, amountPaise | |
| bank_transactions | date, description, amountPaise, currency, reconciliationStatus | Explicitly unavailable without an authoritative source |

Every row uses exact string-or-null fields. Monetary values are base-10 integer strings in paise, without decimal points or exponent notation. Boolean and floating-point values are rejected. null is preserved and prevents a complete financial total. Negative values are limited to trial-balance balancePaise, report amountPaise fields, and bank-transaction amountPaise; other monetary fields are nonnegative. Response currency is INR.

## Draft preparation

Client: Batch4EDraftClient.prepare.

    POST /api/ai/v1/drafts/prepare
    Content-Type: application/json

    {
      "version": "v1",
      "action": {
        "kind": "project_estimate",
        "input": {
          "materials": "100",
          "labour": "50",
          "equipment": "0",
          "subcontractors": "0",
          "overheads": "0",
          "revenue": "200",
          "contingencyPercent": "10",
          "overrunPercent": "20"
        }
      }
    }

Supported action kinds: project_estimate, quotation, expenditure, document_extraction, communication, sales_invoice, purchase_bill, journal, and voice_derived. Inputs are schema-validated, including exact keys, integer minor-unit amounts, journal balance, document lines, and decimal quantity/rate strings.

A strict successful response requires status: "draft", matching actionKind, reviewRequired: true, review flags including verify_source, a JSON-value payload, and persistence: "transient" or "stored". A transient response cannot carry a draftId; a stored response must carry one. The client only prepares or validates drafts. It does not post financial records, approve requests, execute payments, or send communications.

## Contract discrepancy requiring owner resolution

The committed synthetic fixture’s draftExpected.body.data contains status, reviewRequired, persistence, and payload, but omits required actionKind and reviewFlags. The strict AI validator rejects that fixture response. The backend handler contract requires those fields. The fixture was not rewritten; update its owner-approved canonical copy before treating fixture acceptance as fully green.

## Operational boundaries and unverified items

- The main application’s HTTP route implementation and end-to-end connectivity have not been verified. Existing internal TypeScript adapters do not prove route availability.
- The AI transport has a configured timeout and no automatic retry. Server error codes are parsed; live timeout/cancellation behavior is not verified.
- The client’s consent gate remains fail-closed when the authoritative main-app consent check is absent. No cached consent is used.
- Persistent AI draft storage is not claimed by this client.
- source_unverified legacy projections cannot certify authoritative completeness.
- Authentication, consent implementation, and production route security remain outside this compatibility verification.

## Verification performed

Run the isolated offline module with:

    python test_ai17_contract_compat.py -v

The module uses the local shared synthetic fixture, fake HTTP transports, and import stubs only when optional packages are missing. No live services or providers are contacted.

