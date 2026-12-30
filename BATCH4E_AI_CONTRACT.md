# Batch 4E — Vouch / Antigravity proposed contract

Status: transport-independent implementation and synthetic tests only. No HTTP
listener, production snapshot source, persistent draft repository or external
integration is installed. This is a proposal for manual coordination, not
confirmation of AI-16 compatibility. Existing internal V1 adapters remain.

## Financial read

Proposed route: POST /api/ai/v2/financial-read. The application host supplies
the business context and snapshot reader separately from the JSON body.

~~~ts
type Period = { from: string; to: string }; // inclusive ISO calendar dates
type Cursor = { snapshotId: string; offset: number };
type Request = {
  version: "v2"; kind: ExternalKind; limit: number;
  period?: Period; cursor?: Cursor;
};
type Meta = {
  snapshotId: string; businessId: string; kind: CanonicalKind;
  period?: Period; asOf: string; observedAt: string; sourceRef: string;
  currency: "INR"; immutable: true;
  coverage: "complete" | "bounded"; sourceCount: number | null;
};
type Row = { id: string; [field: string]: string | null };
type Response =
  | { version: "v2"; requestedKind: ExternalKind; state: "ready";
      metadata: Meta; rows: Row[]; nextCursor: Cursor | null; completeResult: boolean }
  | { version: "v2"; requestedKind: ExternalKind; state: "stale";
      metadata: Meta; rows: []; nextCursor: null; completeResult: false }
  | { version: "v2"; requestedKind: ExternalKind; state: "unavailable";
      reason: "source_unavailable" | "invalid_source" }
  | { version: "v2"; ok: false;
      error: { code: "invalid_request" | "invalid_source" | "stale_cursor" |
        "unavailable" | "timeout" | "cancelled"; retryable: boolean } };
~~~

Limit is an integer 1–100. Period is required for general_ledger,
trial_balance, profit_and_loss, balance_sheet and cash_flow, and forbidden for
other external kinds. Balance sheet is cumulative through the period end;
the other reports use the inclusive period. A source must implement these
semantics before it can supply a snapshot. Dates and timestamps are ISO
strings, timestamps in UTC. Unknown request fields are rejected.

ExternalKind is the following list. Every row must include id and every listed
field. Values are strings or null, with a nonempty id. Fields ending in Paise
are integer decimal strings, never JSON numbers. A null amount remains null
and prevents completeResult. The metadata currency applies to all amounts.

| Kind | Fields after id |
| --- | --- |
| projects | name, status |
| customers | name |
| suppliers | name |
| vendors | alias of suppliers |
| invoices | number, date, dueDate, customerId, status, totalPaise, outstandingPaise |
| sales_invoices | alias of invoices |
| purchase_bills | number, date, dueDate, supplierId, status, totalPaise, outstandingPaise |
| expenses | date, status, amountPaise, journalId |
| payments | direction, date, amountPaise, voidedAt |
| journals | number, date, status, sourceType, reversalOf |
| general_ledger | entryId, accountId, date, description, debitPaise, creditPaise |
| trial_balance | accountId, code, name, accountType, debitPaise, creditPaise, balancePaise |
| profit_and_loss | accountId, name, category, amountPaise |
| balance_sheet | accountId, name, category, amountPaise |
| cash_flow | category, name, amountPaise |
| budgets | projectId, category, amountPaise |
| milestones | projectId, title, status, dueDate, amountPaise |
| commitments | projectId, status, amountPaise |
| quotations | projectId, number, status, contractPaise, estimatedCostPaise |
| purchase_orders | projectId, number, status, totalPaise, currency |
| expenditure_requests | number, projectId, categoryAccountId, status, amountPaise |
| bank_transactions | date, description, amountPaise, currency, reconciliationStatus |

CanonicalKind uses suppliers and invoices for the two aliases. The existing
vendor directory and sales invoice service justify those aliases in this
proposal. Purchase bills are distinct from sales invoices. requestedKind
preserves the caller's name; metadata.kind is canonical. The internal legacy
reports kind is not an external kind.

INR uses 100 paise per rupee. Report amounts and trial balance balances may
be negative; debit and credit remain nonnegative. Raw bank observations may
be signed and are not ledger postings. The bank currency must be INR.
Purchase-order source totals are exact decimal rupees and are serialized as
totalPaise. No live bank source is supplied. Non-INR data needs a new contract.
Do not convert minor units through Number. Legacy service numeric values
remain limited by their original precision.

~~~json
{"version":"v2","kind":"profit_and_loss","limit":2,
 "period":{"from":"2026-01-01","to":"2026-01-31"}}
~~~

~~~json
{"version":"v2","state":"ready","requestedKind":"profit_and_loss",
 "metadata":{"snapshotId":"example-snapshot","businessId":"example-business",
 "kind":"profit_and_loss","period":{"from":"2026-01-01","to":"2026-01-31"},
 "asOf":"2026-02-01T00:00:00Z","observedAt":"2026-02-01T00:00:01Z",
 "sourceRef":"synthetic","currency":"INR","immutable":true,
 "coverage":"complete","sourceCount":1},
 "rows":[{"id":"income:a","accountId":"a","name":"Sales","category":"income","amountPaise":"12500"}],
 "nextCursor":null,"completeResult":true}
~~~

Pass the returned cursor unchanged. A source must retain the same immutable
snapshot across pages. A changed cursor returns stale_cursor and requires a
restart. Rows are ordered by id. A stale snapshot has no rows. Bounded or
missing monetary data cannot produce completeResult. Even a complete
multi-page snapshot has completeResult=false on each page; a separate
aggregation policy is required before presenting totals as complete.
Maximum source size is 10,000 rows. Freshness is evaluated against the host's
clock and configured maximum age. Source persistence and retention remain
unapproved and unimplemented.

The shared synthetic fixture at docs/fixtures/batch4e_contract.json has fixtureSchemaVersion 1.0.0 and records its V2 read and V1 draft wire versions separately. It contains one exact-shape synthetic row for every available resource, plus an explicit unavailable example for bank_transactions. It is shared input for Vouch backend, OpenCode and Antigravity contract tests. Draft success fixtures include the required actionKind and reviewFlags; verify_source is always present.

The handler delegates to readFinancialSnapshotV2. Existing
readExtendedFinancialProjection uses the bill, ledger, trial-balance,
profit/loss, balance-sheet and cash-flow engines for unverified projections.
These projections are not immutable snapshots and must not be advertised as
one. Cash flow is net journal movement, excluding opening balances and
internal transfers. Existing V1 reads retain their bounded/unverified status.

## Draft preparation

Proposed route: POST /api/ai/v1/drafts/prepare. The handler delegates existing
estimate, quotation, expenditure, text inspection and communication actions
to prepareDraftV1. New document and journal drafts validate inputs without
issuing or posting. A voice action takes a supplied transcript and structured
action; it does not perform speech recognition.

~~~ts
type Estimate = {
  materials: string; labour: string; equipment: string; subcontractors: string;
  overheads: string; revenue: string; contingencyPercent: string; overrunPercent: string;
}; // existing estimate input uses decimal rupees and percentages
type Line = {
  itemId: string | null; description: string; hsnSac: string; quantity: string;
  ratePaise: string; discountPaise: string; taxPercent: string;
};
type Document = {
  counterpartyId: string; date: string; dueDate: string;
  taxMode: "none" | "intra" | "inter"; lines: Line[];
};
type StructuredAction =
  | { kind: "project_estimate"; input: Estimate }
  | { kind: "quotation"; requestId: string; customerId: string; title: string;
      estimate: Estimate; lines: { description: string; quantity: string; unitPaise: string }[];
      targetMarginBasisPoints: string | null }
  | { kind: "expenditure"; input: { claimantName: string; description: string;
      amountRupees: string; categoryAccountId: string; date: string } }
  | { kind: "document_extraction"; text: string }
  | { kind: "communication"; input: { requestId: string; kind: string;
      audience: string; subject: string; body: string; relatedIds: string[] } }
  | ({ kind: "sales_invoice" | "purchase_bill" } & Document)
  | { kind: "journal"; date: string; memo: string; lines: {
      accountId: string; debitPaise: string; creditPaise: string; description?: string }[] };
type DraftRequest = {
  version: "v1"; action: StructuredAction |
    { kind: "voice_derived"; transcript: string; action: StructuredAction };
  reviewFlags?: ("verify_amounts" | "verify_tax" | "verify_counterparty" | "verify_source")[];
  requestId?: string;
};
type DraftResponse =
  | { version: "v1"; ok: true; data: { status: "draft"; reviewRequired: true;
      actionKind: DraftKind; reviewFlags: ReviewFlag[]; payload: JsonValue;
      persistence: "transient" | "stored"; draftId?: string } }
  | { version: "v1"; ok: false; error: {
      code: "invalid_request" | "idempotency_conflict" | "unavailable"; retryable: boolean } };
~~~

DraftKind is the StructuredAction discriminant plus voice_derived. JsonValue
is null, boolean, string, finite number, an array of JsonValue, or a string-keyed
object of JsonValue. Every action result is tagged with actionKind; its payload
uses the existing estimate/quotation/communication calculation or the exact
validated draft shape above. BigInt values become decimal strings. A host must
not interpret an unknown payload field as a posted record.

Document lines use minor units and decimal quantity/percentage strings.
Document tax calculation is deferred to the existing review workflow.
Journal lines must balance in integer paise. Existing expenditure input uses
decimal rupees. Estimate outputs and other BigInt values are serialized as
integer strings. Document findings are unverified. Communication kinds are
customer_payment_reminder, quotation_draft, supplier_message, project_update,
ca_document_request and financial_summary. Existing validators govern inputs.
verify_source is always included. No action posts, approves, pays, issues or
sends anything.

Without requestId the result is transient. With requestId, a repository must
atomically insert or return the existing draft for the business/request pair.
Identical input returns the same draft; changed input returns 409. No repository
is installed, so requests requiring persistence return 503 unless a host
supplies one. Retention and production storage need separate approval.

## Outcomes

Financial read status codes are 200 ready/stale, 400 invalid request,
409 stale cursor, 502 invalid source, 503 unavailable and 504 timeout.
Unavailable and invalid source can return the v2 unavailable body. The internal
cancelled result uses 499; a disconnected transport may not return a response.
Default timeout is 10 seconds; cancellation depends on reader cooperation.
No automatic retries. Drafts return 400 invalid request, 409 idempotency
conflict or 503 unavailable. The synthetic fixture is
docs/fixtures/batch4e_contract.json.

## Approval gates and handoff

No HTTP endpoints are listening. Authentication issuer, audience, service
identity and production authorization remain for the authorized architecture
owner. No operational security configuration was changed. Consent authority,
scope/version/expiry/revocation semantics and enforcement remain unimplemented
pending that owner's review. Production snapshot persistence, source coverage,
draft storage and database validation are separate approvals. Antigravity
must confirm the wire schemas, aliases, source requirements, freshness,
idempotency and error handling before transport integration.
