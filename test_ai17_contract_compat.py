import json
import sys
import types
import unittest
from pathlib import Path

# Keep contract tests runnable offline when optional integration packages are absent.
if "httpx" not in sys.modules:
    try:
        import httpx  # noqa: F401
    except ModuleNotFoundError:
        module = types.ModuleType("httpx")
        module.Client = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Tests must use mocked HTTP transport.")
        )
        sys.modules["httpx"] = module
try:
    import pandas  # noqa: F401
except ModuleNotFoundError:
    module = types.ModuleType("pandas")
    module.DataFrame = object
    sys.modules["pandas"] = module

from backend.data.batch4e_contract import (
    Batch4EDraftClient,
    Batch4EFinancialClient,
    ContractValidationError,
    EXTERNAL_KIND_FIELDS,
    PERIOD_REQUIRED_KINDS,
    canonical_kind,
    parse_paise_str,
    rupees_to_paise_str,
    validate_draft_request,
    validate_draft_response,
    validate_financial_read_response,
)
from backend.data.vouch_adapter import DataEnvelope, safe_sum_minor_units


FIXTURE = json.loads(Path(__file__).with_name("batch4e_contract.json").read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def post(self, url, *, json):
        self.calls.append((url, json))
        if not self.responses:
            raise AssertionError("Unexpected mocked request.")
        return FakeResponse(self.responses.pop(0))


def project_page(ids, *, snapshot="example-snapshot", count=3, next_offset=None,
                 coverage="complete", source_ref="synthetic"):
    body = json.loads(json.dumps(FIXTURE["readResponse"]["body"]))
    body["metadata"].update(snapshotId=snapshot, sourceCount=count, coverage=coverage, sourceRef=source_ref)
    body["rows"] = [{"id": item, "name": item, "status": "active"} for item in ids]
    body["nextCursor"] = (
        {"snapshotId": snapshot, "offset": next_offset} if next_offset is not None else None
    )
    body["completeResult"] = bool(coverage == "complete" and count == len(ids) and next_offset is None)
    return body


class AI17ContractCompatibilityTests(unittest.TestCase):
    def test_shared_fixture_financial_read_and_draft_request(self):
        body = FIXTURE["readResponse"]["body"]
        result = validate_financial_read_response(
            body,
            expected_requested_kind=FIXTURE["readRequest"]["kind"],
            expected_business_id="example-business",
            now_ms=FIXTURE["clock"]["nowMs"],
            max_age_ms=FIXTURE["clock"]["maxAgeMs"],
        )
        self.assertEqual(result["metadata"]["currency"], "INR")
        self.assertEqual(validate_draft_request(FIXTURE["draftRequest"])["version"], "v1")
        # Corrected fixture (ff40c9d) includes actionKind and reviewFlags with verify_source.
        draft_ok = validate_draft_response(
            FIXTURE["draftExpected"]["body"],
            expected_action_kind=FIXTURE["draftRequest"]["action"]["kind"],
        )
        self.assertEqual(draft_ok["data"]["actionKind"], "project_estimate")
        self.assertIn("verify_source", draft_ok["data"]["reviewFlags"])

        # Negative test retained: omitting required contract fields must still fail strictly.
        for missing_key in ("actionKind", "reviewFlags"):
            malformed = json.loads(json.dumps(FIXTURE["draftExpected"]["body"]))
            del malformed["data"][missing_key]
            with self.subTest(missing_key=missing_key), self.assertRaisesRegex(
                ContractValidationError, "missing required contract fields"
            ):
                validate_draft_response(malformed)

        # Validate all 21 resourceExamples and the explicit unavailable bank_transactions example.
        self.assertEqual(FIXTURE["fixtureSchemaVersion"], "1.0.0")
        self.assertEqual(len(FIXTURE["resourceExamples"]), 21)
        for kind, row in FIXTURE["resourceExamples"].items():
            meta = {
                "snapshotId": "fixture-snap",
                "businessId": "example-business",
                "kind": canonical_kind(kind),
                "asOf": "2026-01-01T00:00:00Z",
                "observedAt": "2026-01-01T00:00:01Z",
                "sourceRef": "synthetic",
                "currency": "INR",
                "immutable": True,
                "coverage": "complete",
                "sourceCount": 1,
            }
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
                    now_ms=FIXTURE["clock"]["nowMs"],
                    max_age_ms=FIXTURE["clock"]["maxAgeMs"],
                )
                self.assertEqual(res["metadata"]["kind"], canonical_kind(kind))

        unavail_ex = FIXTURE["unavailableResourceExamples"][0]
        self.assertEqual(unavail_ex["kind"], "bank_transactions")
        self.assertEqual(unavail_ex["status"], 503)
        self.assertEqual(
            validate_financial_read_response(
                unavail_ex["body"],
                expected_requested_kind=unavail_ex["kind"],
            )["state"],
            "unavailable",
        )

    def test_all_22_external_resource_names_and_aliases(self):
        self.assertEqual(len(EXTERNAL_KIND_FIELDS), 22)
        self.assertEqual(canonical_kind("vendors"), "suppliers")
        self.assertEqual(canonical_kind("sales_invoices"), "invoices")
        with self.assertRaises(ContractValidationError):
            canonical_kind("bank_transaction")

    def test_exact_money_parsing_and_resource_negative_semantics(self):
        self.assertEqual(parse_paise_str("9007199254740993"), 9007199254740993)
        self.assertEqual(parse_paise_str("-9007199254740993", allow_negative=True), -9007199254740993)
        self.assertIsNone(parse_paise_str(None))
        self.assertEqual(rupees_to_paise_str("90071992547409.93"), "9007199254740993")
        self.assertEqual(rupees_to_paise_str("0"), "0")
        self.assertEqual(rupees_to_paise_str("0001.2"), "120")
        for invalid in (True, 1.0, "-0", "-00", "1.0", "-1", ""):
            with self.subTest(invalid=invalid), self.assertRaises(ContractValidationError):
                parse_paise_str(invalid)
        for invalid in (True, 1.0, "1.001", "-1", "1e2", ""):
            with self.subTest(rupees=invalid), self.assertRaises(ContractValidationError):
                rupees_to_paise_str(invalid)

        trial = {
            "version": "v2", "state": "ready", "requestedKind": "trial_balance",
            "metadata": {
                "snapshotId": "s", "businessId": "b", "kind": "trial_balance",
                "period": {"from": "2026-01-01", "to": "2026-01-31"},
                "asOf": "2026-01-31T00:00:00Z", "observedAt": "2026-01-31T00:00:01Z",
                "sourceRef": "synthetic", "currency": "INR", "immutable": True,
                "coverage": "complete", "sourceCount": 1,
            },
            "rows": [{
                "id": "a", "accountId": "acct", "code": "100", "name": "Cash",
                "accountType": "asset", "debitPaise": "0", "creditPaise": "0", "balancePaise": "-1",
            }],
            "nextCursor": None, "completeResult": False,
        }
        validate_financial_read_response(trial)
        trial["rows"][0]["debitPaise"] = "-1"
        with self.assertRaises(ContractValidationError):
            validate_financial_read_response(trial)

    def test_shared_fixture_client_uses_v2_route_and_request(self):
        transport = FakeTransport([FIXTURE["readResponse"]["body"]])
        client = Batch4EFinancialClient(
            "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
        )
        result = client.read_page(
            "projects", 2, expected_business_id="example-business",
            now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
        )
        self.assertEqual(result["state"], "ready")
        self.assertEqual(transport.calls[0][0], "https://vouch.invalid/api/ai/v2/financial-read")
        self.assertEqual(transport.calls[0][1], FIXTURE["readRequest"])

    def test_unavailable_resource_is_explicit_and_not_fabricated(self):
        unavailable = {
            "version": "v2", "state": "unavailable", "requestedKind": "bank_transactions",
            "reason": "source_unavailable",
        }
        transport = FakeTransport([unavailable])
        client = Batch4EFinancialClient(
            "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
        )
        self.assertEqual(client.read_page("bank_transactions", 10), unavailable)
        self.assertEqual(len(transport.calls), 1)

    def test_complete_multi_page_snapshot_aggregates_only_with_full_evidence(self):
        transport = FakeTransport([
            project_page(["a", "b"], count=3, next_offset=2),
            project_page(["c"], count=3),
        ])
        client = Batch4EFinancialClient(
            "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
        )
        result = client.fetch_all_pages(
            "projects", 2, expected_business_id="example-business",
            now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
        )
        self.assertTrue(result["authoritativeComplete"])
        self.assertEqual([row["id"] for row in result["rows"]], ["a", "b", "c"])
        self.assertEqual(transport.calls[1][1]["cursor"], {"snapshotId": "example-snapshot", "offset": 2})

    def test_changed_snapshot_missing_page_and_repeated_rows_fail_closed(self):
        client = Batch4EFinancialClient("https://vouch.invalid", consent_checker=lambda: True)
        changed = FakeTransport([
            project_page(["a", "b"], next_offset=2), project_page(["c"], snapshot="changed"),
        ])
        client._client_factory = lambda: changed
        with self.assertRaises(ContractValidationError):
            client.fetch_all_pages(
                "projects", 2, expected_business_id="example-business",
                now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
            )

        missing = FakeTransport([
            project_page(["a", "b"], count=4, next_offset=2), project_page(["c"], count=4),
        ])
        client._client_factory = lambda: missing
        with self.assertRaisesRegex(ContractValidationError, "aggregation mismatch"):
            client.fetch_all_pages(
                "projects", 2, expected_business_id="example-business",
                now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
            )

        repeated = FakeTransport([
            project_page(["a", "b"], next_offset=2), project_page(["b"], count=3),
        ])
        client._client_factory = lambda: repeated
        with self.assertRaisesRegex(ContractValidationError, "Duplicate row id"):
            client.fetch_all_pages(
                "projects", 2, expected_business_id="example-business",
                now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
            )

    def test_stale_page_is_returned_without_aggregation(self):
        body = project_page(["a"], count=1)
        body.update(state="stale", rows=[], nextCursor=None, completeResult=False)
        transport = FakeTransport([body])
        client = Batch4EFinancialClient(
            "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
        )
        result = client.fetch_all_pages(
            "projects", 1, expected_business_id="example-business",
            now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"],
        )
        self.assertEqual(result["state"], "stale")
        self.assertEqual(result["rows"], [])

    def test_bounded_unverified_null_and_without_freshness_never_complete(self):
        cases = (
            ("synthetic", "bounded", False, True),
            ("source_unverified", "complete", False, True),
            ("synthetic", "complete", True, True),
            ("synthetic", "complete", False, False),
        )
        for source_ref, coverage, null_amount, provide_clock in cases:
            with self.subTest(source_ref=source_ref, coverage=coverage, null_amount=null_amount):
                body = project_page(["a"], count=1, coverage=coverage, source_ref=source_ref)
                body.update(
                    requestedKind="payments",
                    metadata={**body["metadata"], "kind": "payments"},
                    rows=[{"id": "a", "direction": "in", "date": "2026-01-01",
                           "amountPaise": None if null_amount else "100", "voidedAt": None}],
                    completeResult=provide_clock and not null_amount and coverage == "complete" and source_ref != "source_unverified",
                )
                transport = FakeTransport([body])
                client = Batch4EFinancialClient(
                    "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
                )
                kwargs = {"expected_business_id": "example-business"}
                if provide_clock:
                    kwargs.update(now_ms=FIXTURE["clock"]["nowMs"], max_age_ms=FIXTURE["clock"]["maxAgeMs"])
                result = client.fetch_all_pages("payments", 1, **kwargs)
                self.assertFalse(result["authoritativeComplete"])

    def test_currency_and_snapshot_request_validation(self):
        body = project_page(["a"], count=1)
        body.update(
            requestedKind="purchase_orders",
            metadata={**body["metadata"], "kind": "purchase_orders"},
            rows=[{"id": "a", "projectId": "p", "number": "PO-1",
                   "status": "open", "totalPaise": "1", "currency": "USD"}],
            completeResult=False,
        )
        with self.assertRaisesRegex(ContractValidationError, "currency"):
            validate_financial_read_response(body)
        with self.assertRaises(ContractValidationError):
            Batch4EFinancialClient("https://vouch.invalid", consent_checker=lambda: True).read_page(
                "projects", 1, cursor={"snapshotId": "s", "offset": 0}
            )

    def test_draft_handoff_validates_schema_and_remains_transient(self):
        request = {
            "version": "v1",
            "action": {
                "kind": "project_estimate",
                "input": {
                    "materials": "100", "labour": "50", "equipment": "0", "subcontractors": "0",
                    "overheads": "0", "revenue": "200", "contingencyPercent": "10", "overrunPercent": "20",
                },
            },
        }
        response = {
            "version": "v1", "ok": True,
            "data": {
                "status": "draft", "actionKind": "project_estimate", "reviewRequired": True,
                "reviewFlags": ["verify_source"], "persistence": "transient",
                "payload": {"totalCost": "16500", "profit": "3500"},
            },
        }
        transport = FakeTransport([response])
        client = Batch4EDraftClient(
            "https://vouch.invalid", client_factory=lambda: transport, consent_checker=lambda: True
        )
        self.assertEqual(client.prepare(request), response)
        self.assertEqual(transport.calls[0][0], "https://vouch.invalid/api/ai/v1/drafts/prepare")
        self.assertEqual(transport.calls[0][1], request)
        self.assertNotIn("draftId", response["data"])
        with self.assertRaises(ContractValidationError):
            validate_draft_response(response, expected_action_kind="quotation")

    def test_all_supported_draft_action_kinds_validate_without_execution(self):
        estimate = {
            "materials": "100", "labour": "50", "equipment": "0", "subcontractors": "0",
            "overheads": "0", "revenue": "200", "contingencyPercent": "10", "overrunPercent": "20",
        }
        document_line = {
            "itemId": None, "description": "Work", "hsnSac": "9983",
            "quantity": "1", "ratePaise": "100", "discountPaise": "0", "taxPercent": "18",
        }
        actions = [
            {"kind": "project_estimate", "input": estimate},
            {"kind": "quotation", "requestId": "q-1", "customerId": "c-1", "title": "Site",
             "estimate": estimate, "lines": [{"description": "Work", "quantity": "1", "unitPaise": "100"}],
             "targetMarginBasisPoints": "1500"},
            {"kind": "expenditure", "input": {"claimantName": "User", "description": "Travel",
             "amountRupees": "10.00", "categoryAccountId": "expense-1", "date": "2026-01-01"}},
            {"kind": "document_extraction", "text": "Synthetic invoice text"},
            {"kind": "communication", "input": {"requestId": "m-1", "kind": "supplier_message",
             "audience": "supplier-1", "subject": "Draft", "body": "Review this draft.", "relatedIds": ["po-1"]}},
            {"kind": "sales_invoice", "counterpartyId": "c-1", "date": "2026-01-01",
             "dueDate": "2026-01-31", "taxMode": "intra", "lines": [document_line]},
            {"kind": "purchase_bill", "counterpartyId": "s-1", "date": "2026-01-01",
             "dueDate": "2026-01-31", "taxMode": "none", "lines": [document_line]},
            {"kind": "journal", "date": "2026-01-01", "memo": "Synthetic",
             "lines": [{"accountId": "a", "debitPaise": "100", "creditPaise": "0"},
                       {"accountId": "b", "debitPaise": "0", "creditPaise": "100"}]},
            {"kind": "voice_derived", "transcript": "Prepare an invoice.",
             "action": {"kind": "document_extraction", "text": "Synthetic source"}},
        ]
        for action in actions:
            with self.subTest(kind=action["kind"]):
                self.assertEqual(validate_draft_request({"version": "v1", "action": action})["version"], "v1")

    def test_action_shapes_reject_unknown_fields_and_unbalanced_journals(self):
        request = {
            "version": "v1",
            "action": {
                "kind": "sales_invoice", "counterpartyId": "customer-1",
                "date": "2026-01-01", "dueDate": "2026-01-31", "taxMode": "intra",
                "lines": [{
                    "itemId": None, "description": "Work", "hsnSac": "9983",
                    "quantity": "1.5", "ratePaise": "100", "discountPaise": "0", "taxPercent": "18",
                }],
            },
        }
        validate_draft_request(request)
        request["action"]["unexpected"] = True
        with self.assertRaises(ContractValidationError):
            validate_draft_request(request)

        journal = {
            "version": "v1",
            "action": {"kind": "journal", "date": "2026-01-01", "memo": "test", "lines": [
                {"accountId": "a", "debitPaise": "100", "creditPaise": "0"},
                {"accountId": "b", "debitPaise": "0", "creditPaise": "99"},
            ]},
        }
        with self.assertRaisesRegex(ContractValidationError, "balance"):
            validate_draft_request(journal)

    def test_legacy_aggregation_rejects_stale_partial_and_null_values(self):
        stale = safe_sum_minor_units(DataEnvelope("invoices", "b", [{"amount": 5}], is_stale=True), "amount")
        self.assertEqual(stale["status"], "stale")
        self.assertIsNone(stale["total_minor"])
        paged = safe_sum_minor_units(DataEnvelope("invoices", "b", [{"amount": 5}], next_cursor="next"), "amount")
        self.assertEqual(paged["status"], "incomplete")
        self.assertIsNone(paged["total_minor"])
        missing = safe_sum_minor_units(DataEnvelope("invoices", "b", [{"amount": 5}, {"amount": None}]), "amount")
        self.assertEqual(missing["status"], "incomplete")
        self.assertIsNone(missing["total_minor"])
        over_count = safe_sum_minor_units(
            DataEnvelope("invoices", "b", [{"amount": 5}], total_available=2), "amount"
        )
        self.assertEqual(over_count["status"], "incomplete")
        self.assertIsNone(over_count["total_minor"])
        complete = safe_sum_minor_units(DataEnvelope("invoices", "b", [{"amount": 5}, {"amount": -2}]), "amount")
        self.assertEqual(complete["total_minor"], 3)


if __name__ == "__main__":
    unittest.main()

