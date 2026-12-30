"""AI-17 offline verification against BATCH4E_AI_CONTRACT.md and batch4e_contract.json.

Uses the real shared fixture on disk and mocked HTTP transport only.
Zero live connectivity, zero dependency installs, zero operational DB access.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from backend.data.batch4e_contract import (
    AuthoritativeConsentUnavailableError,
    Batch4EDraftClient,
    Batch4EFinancialClient,
    CANONICAL_KIND_ALIASES,
    ContractValidationError,
    EXTERNAL_KIND_FIELDS,
    PERIOD_REQUIRED_KINDS,
    build_financial_read_request,
    build_project_estimate_payload,
    canonical_kind,
    parse_paise_str,
    rupees_to_paise_str,
    validate_draft_request,
    validate_draft_response,
    validate_financial_read_response,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "batch4e_contract.json"


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url: str, json: dict):
        self.calls.append((url, json))
        return _FakeResp(self._responses.pop(0))


def _meta(kind: str, snap: str = "snap-1", coverage: str = "complete", source_count: int | None = 1, source_ref: str = "synthetic"):
    return {
        "snapshotId": snap,
        "businessId": "biz-1",
        "kind": canonical_kind(kind),
        "asOf": "2026-01-01T00:00:00Z",
        "observedAt": "2026-01-01T00:00:01Z",
        "sourceRef": source_ref,
        "currency": "INR",
        "immutable": True,
        "coverage": coverage,
        "sourceCount": source_count,
    }


class AI17Batch4ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    def test_shared_fixture_compatibility(self) -> None:
        read_req = self.fixture["readRequest"]
        built = build_financial_read_request(read_req["kind"], read_req["limit"])
        self.assertEqual(built, read_req)

        read_body = self.fixture["readResponse"]["body"]
        clock = self.fixture["clock"]
        validated = validate_financial_read_response(
            read_body,
            expected_requested_kind=read_req["kind"],
            now_ms=clock["nowMs"],
            max_age_ms=clock["maxAgeMs"],
        )
        self.assertTrue(validated["completeResult"])

        draft_req = self.fixture["draftRequest"]
        validate_draft_request(draft_req)
        payload = build_project_estimate_payload(draft_req["action"]["input"])
        self.assertEqual(payload, self.fixture["draftExpected"]["body"]["data"]["payload"])

        # Corrected fixture (fixtureSchemaVersion 1.0.0) passes strict validation.
        self.assertEqual(self.fixture["fixtureSchemaVersion"], "1.0.0")
        self.assertEqual(
            self.fixture["contractVersions"],
            {"financialRead": "v2", "draftPrepare": "v1"},
        )
        draft_ok = validate_draft_response(
            self.fixture["draftExpected"]["body"],
            require_strict_envelope=True,
        )
        self.assertEqual(draft_ok["data"]["actionKind"], "project_estimate")
        self.assertIn("verify_source", draft_ok["data"]["reviewFlags"])

        # Validate every available resource example (21) and unavailable example (bank_transactions).
        resource_examples = self.fixture["resourceExamples"]
        self.assertEqual(len(resource_examples), 21)
        clock = self.fixture["clock"]
        for kind, row in resource_examples.items():
            meta = _meta(kind, snap="snap-fixture", source_count=1)
            meta["businessId"] = "example-business"
            if kind in PERIOD_REQUIRED_KINDS:
                meta["period"] = {"from": "2026-01-01", "to": "2026-01-31"}
            envelope = {
                "version": "v2",
                "state": "ready",
                "requestedKind": kind,
                "metadata": meta,
                "rows": [row],
                "nextCursor": None,
                "completeResult": True,
            }
            with self.subTest(resource=kind):
                res = validate_financial_read_response(
                    envelope,
                    expected_requested_kind=kind,
                    expected_business_id="example-business",
                    now_ms=clock["nowMs"],
                    max_age_ms=clock["maxAgeMs"],
                )
                self.assertTrue(res["completeResult"])

        unavailable_examples = self.fixture["unavailableResourceExamples"]
        self.assertEqual(len(unavailable_examples), 1)
        unavail_ex = unavailable_examples[0]
        self.assertEqual(unavail_ex["kind"], "bank_transactions")
        self.assertEqual(unavail_ex["status"], 503)
        self.assertEqual(
            validate_financial_read_response(
                unavail_ex["body"],
                expected_requested_kind=unavail_ex["kind"],
            )["state"],
            "unavailable",
        )

        # Retain negative tests: missing actionKind or reviewFlags must still be rejected.
        for missing_key in ("actionKind", "reviewFlags"):
            malformed = json.loads(json.dumps(self.fixture["draftExpected"]["body"]))
            del malformed["data"][missing_key]
            with self.subTest(missing_key=missing_key), self.assertRaises(ContractValidationError):
                validate_draft_response(malformed, require_strict_envelope=True)

        no_verify = json.loads(json.dumps(self.fixture["draftExpected"]["body"]))
        no_verify["data"]["reviewFlags"] = ["verify_amounts"]
        with self.assertRaises(ContractValidationError):
            validate_draft_response(no_verify, require_strict_envelope=True)

    def test_all_22_resources_aliases_and_period_rules(self) -> None:
        self.assertEqual(len(EXTERNAL_KIND_FIELDS), 22)
        self.assertEqual(CANONICAL_KIND_ALIASES, {"vendors": "suppliers", "sales_invoices": "invoices"})
        self.assertEqual(canonical_kind("vendors"), "suppliers")
        self.assertEqual(canonical_kind("sales_invoices"), "invoices")
        self.assertEqual(canonical_kind("purchase_bills"), "purchase_bills")

        for kind in EXTERNAL_KIND_FIELDS:
            if kind in PERIOD_REQUIRED_KINDS:
                with self.assertRaises(ContractValidationError):
                    build_financial_read_request(kind, 10)
                req = build_financial_read_request(kind, 10, period={"from": "2026-01-01", "to": "2026-01-31"})
                self.assertIn("period", req)
            else:
                with self.assertRaises(ContractValidationError):
                    build_financial_read_request(kind, 10, period={"from": "2026-01-01", "to": "2026-01-31"})
                req = build_financial_read_request(kind, 10)
                self.assertNotIn("period", req)

        # Reject unknown request fields and bad limits
        with self.assertRaises(ContractValidationError):
            build_financial_read_request("projects", 10, extra_fields={"businessId": "hack"})
        with self.assertRaises(ContractValidationError):
            build_financial_read_request("projects", 101)
        with self.assertRaises(ContractValidationError):
            build_financial_read_request("projects", True)  # type: ignore[arg-type]

    def test_exact_paise_precision_signed_rules_and_nulls(self) -> None:
        big = "90071992547409930123"
        self.assertEqual(parse_paise_str(big), 90071992547409930123)
        self.assertEqual(parse_paise_str("-12500", allow_negative=True), -12500)
        self.assertIsNone(parse_paise_str(None, allow_null=True))
        self.assertEqual(rupees_to_paise_str("1234.56"), "123456")

        for bad in (123, 12.5, True, "12.50", "1e5", " 100", ""):
            with self.assertRaises(ContractValidationError):
                parse_paise_str(bad)
        with self.assertRaises(ContractValidationError):
            parse_paise_str("-1", allow_negative=False)

        # Null amount prevents completeResult=true
        null_resp = {
            "version": "v2",
            "state": "ready",
            "requestedKind": "expenses",
            "metadata": _meta("expenses"),
            "rows": [{"id": "e1", "date": "2026-01-01", "status": "posted", "amountPaise": None, "journalId": None}],
            "nextCursor": None,
            "completeResult": True,
        }
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(null_resp)

        # Negative trial balance debit rejected; negative balance allowed
        tb_bad = {
            "version": "v2",
            "state": "ready",
            "requestedKind": "trial_balance",
            "metadata": {**_meta("trial_balance"), "period": {"from": "2026-01-01", "to": "2026-01-31"}},
            "rows": [{
                "id": "t1", "accountId": "a1", "code": "100", "name": "Cash",
                "accountType": "asset", "debitPaise": "-1", "creditPaise": "0", "balancePaise": "-1",
            }],
            "nextCursor": None,
            "completeResult": False,
        }
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(tb_bad)

        # Bank currency must be INR
        bank_bad = {
            "version": "v2",
            "state": "ready",
            "requestedKind": "bank_transactions",
            "metadata": _meta("bank_transactions"),
            "rows": [{
                "id": "b1", "date": "2026-01-01", "description": "wire",
                "amountPaise": "-500", "currency": "USD", "reconciliationStatus": "unmatched",
            }],
            "nextCursor": None,
            "completeResult": False,
        }
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(bank_bad)

    def test_snapshot_integrity_pagination_and_unverified_source(self) -> None:
        # Unverified legacy source cannot certify completeResult=true
        unver = {
            "version": "v2",
            "state": "ready",
            "requestedKind": "projects",
            "metadata": _meta("projects", source_ref="source_unverified"),
            "rows": [{"id": "p1", "name": "Site", "status": "active"}],
            "nextCursor": None,
            "completeResult": True,
        }
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(unver)

        # Duplicate / unsorted IDs rejected
        dup = {
            "version": "v2",
            "state": "ready",
            "requestedKind": "customers",
            "metadata": _meta("customers", source_count=2),
            "rows": [{"id": "c2", "name": "B"}, {"id": "c1", "name": "A"}],
            "nextCursor": None,
            "completeResult": False,
        }
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(dup)

        # Stale response must have empty rows
        stale_ok = {
            "version": "v2",
            "state": "stale",
            "requestedKind": "projects",
            "metadata": _meta("projects"),
            "rows": [],
            "nextCursor": None,
            "completeResult": False,
        }
        self.assertEqual(validate_financial_read_response(stale_ok)["state"], "stale")

        # Bank transactions unavailable
        unavail = {
            "version": "v2",
            "state": "unavailable",
            "requestedKind": "bank_transactions",
            "reason": "source_unavailable",
        }
        self.assertEqual(validate_financial_read_response(unavail)["state"], "unavailable")

        # Multi-page read succeeds when snapshotId stays consistent and completeResult=False per page
        fake_ok = _FakeClient([
            {
                "version": "v2",
                "state": "ready",
                "requestedKind": "vendors",
                "metadata": _meta("vendors", snap="snap-mp", source_count=2),
                "rows": [{"id": "v1", "name": "ABC Traders"}],
                "nextCursor": {"snapshotId": "snap-mp", "offset": 1},
                "completeResult": False,
            },
            {
                "version": "v2",
                "state": "ready",
                "requestedKind": "vendors",
                "metadata": _meta("vendors", snap="snap-mp", source_count=2),
                "rows": [{"id": "v2", "name": "Mehta Logistics"}],
                "nextCursor": None,
                "completeResult": False,
            },
        ])
        client = Batch4EFinancialClient(
            "https://mock.local",
            client_factory=lambda: fake_ok,
            consent_checker=lambda: True,
        )
        agg = client.fetch_all_pages(
            "vendors",
            limit=1,
            expected_business_id="biz-1",
            now_ms=1767225660000,
            max_age_ms=120000,
        )
        self.assertEqual(len(agg["rows"]), 2)
        self.assertTrue(agg["authoritativeComplete"])
        self.assertTrue(fake_ok.calls[0][0].endswith("/api/ai/v2/financial-read"))

        # Changed snapshotId across pages raises stale_cursor
        fake_drift = _FakeClient([
            {
                "version": "v2",
                "state": "ready",
                "requestedKind": "customers",
                "metadata": _meta("customers", snap="snap-A", source_count=2),
                "rows": [{"id": "c1", "name": "A"}],
                "nextCursor": {"snapshotId": "snap-A", "offset": 1},
                "completeResult": False,
            },
            {
                "version": "v2",
                "state": "ready",
                "requestedKind": "customers",
                "metadata": _meta("customers", snap="snap-B", source_count=2),
                "rows": [{"id": "c2", "name": "B"}],
                "nextCursor": None,
                "completeResult": False,
            },
        ])
        client_drift = Batch4EFinancialClient(
            "https://mock.local",
            client_factory=lambda: fake_drift,
            consent_checker=lambda: True,
        )
        with self.assertRaises(ContractValidationError) as ctx:
            client_drift.fetch_all_pages("customers", limit=1)
        self.assertEqual(ctx.exception.code, "stale_cursor")

    def test_draft_preparation_all_kinds_and_journal_balance(self) -> None:
        # Balanced journal passes
        j_req = {
            "version": "v1",
            "action": {
                "kind": "journal",
                "date": "2026-01-01",
                "memo": "Accrual",
                "lines": [
                    {"accountId": "exp", "debitPaise": "50000", "creditPaise": "0"},
                    {"accountId": "ap", "debitPaise": "0", "creditPaise": "50000"},
                ],
            },
            "reviewFlags": ["verify_amounts"],
        }
        validate_draft_request(j_req)

        # Unbalanced journal rejected
        j_bad = json.loads(json.dumps(j_req))
        j_bad["action"]["lines"][1]["creditPaise"] = "49999"
        with self.assertRaises(ContractValidationError):
            validate_draft_request(j_bad)

        # Voice-derived wraps structured action
        validate_draft_request({
            "version": "v1",
            "action": {
                "kind": "voice_derived",
                "transcript": "Create reminder for Client A",
                "action": {
                    "kind": "communication",
                    "input": {
                        "requestId": "c1",
                        "kind": "customer_payment_reminder",
                        "audience": "client",
                        "subject": "Reminder",
                        "body": "Please pay.",
                        "relatedIds": ["inv-1"],
                    },
                },
            },
        })

        # Mocked POST /api/ai/v1/drafts/prepare returning stored draft
        fake = _FakeClient([{
            "version": "v1",
            "ok": True,
            "data": {
                "status": "draft",
                "reviewRequired": True,
                "actionKind": "journal",
                "reviewFlags": ["verify_source", "verify_amounts"],
                "payload": j_req["action"],
                "persistence": "stored",
                "draftId": "draft-123",
            },
        }])
        draft_client = Batch4EDraftClient(
            "https://mock.local",
            client_factory=lambda: fake,
            consent_checker=lambda: True,
        )
        res = draft_client.prepare({**j_req, "requestId": "req-123"})
        self.assertEqual(res["data"]["draftId"], "draft-123")
        self.assertTrue(fake.calls[0][0].endswith("/api/ai/v1/drafts/prepare"))

        # Conflict / unavailable errors validate cleanly
        validate_draft_response({"version": "v1", "ok": False, "error": {"code": "idempotency_conflict", "retryable": False}})
        validate_draft_response({"version": "v1", "ok": False, "error": {"code": "unavailable", "retryable": True}})

    def test_consent_unavailable_fails_closed(self) -> None:
        fin = Batch4EFinancialClient("https://mock.local", consent_checker=None)
        with self.assertRaises(AuthoritativeConsentUnavailableError):
            fin.read_page("projects", 1)

        draft = Batch4EDraftClient("https://mock.local", consent_checker=lambda: False)
        with self.assertRaises(AuthoritativeConsentUnavailableError):
            draft.prepare(self.fixture["draftRequest"])


if __name__ == "__main__":
    unittest.main()
