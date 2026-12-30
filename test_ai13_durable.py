"""AI-13 offline tests for durable state, isolation, concurrency, and data contracts.

All databases are isolated temporary SQLite files; no external services are called.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

import db
from backend.auth import AuthContext
from backend.data.vouch_adapter import (
    MoneyValue,
    VouchIntegrationError,
    parse_envelope,
    safe_sum_minor_units,
)
from backend.database.schema import init_dashboard_schema
from backend.services.actions import propose_draft_action
from backend.services.business_profile import (
    get_profile,
    get_revisions,
    list_project_estimates,
    record_project_estimate,
    set_consent_revoked,
    update_profile,
)
from backend.services.monitoring import (
    acknowledge_alert,
    evaluate_alerts,
    list_alerts,
    record_alerts,
    resolve_alert,
)
from backend.services.proactive_jobs import get_job, run_monitoring_job
from backend.services.usage import UsageTracker


class AI13DurableTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._old_hs = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "ai13_test.db"
        db.init_db()
        init_dashboard_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        if self._old_hs is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hs
        self._tmp.cleanup()

    def test_profile_persistence_provenance_and_staleness(self) -> None:
        # Initially empty profile is marked stale
        empty = get_profile("biz-a")
        self.assertTrue(empty["is_stale"])

        update_profile(
            "biz-a",
            {"default_margin_pct": 22},
            section="facts",
            source_type="user_confirmed",
            confirmed=True,
            updated_by="owner-1",
        )
        prof = get_profile("biz-a")
        self.assertEqual(prof["facts"]["default_margin_pct"], 22)
        self.assertFalse(prof["is_stale"])

        # AI-suggested values cannot be marked confirmed
        with self.assertRaises(ValueError):
            update_profile(
                "biz-a",
                {"default_margin_pct": 50},
                section="facts",
                source_type="ai_suggested",
                confirmed=True,
            )

        # Unconfirmed AI suggestions cannot overwrite confirmed facts, but are logged
        update_profile(
            "biz-a",
            {"default_margin_pct": 50},
            section="facts",
            source_type="ai_suggested",
            confirmed=False,
        )
        self.assertEqual(get_profile("biz-a")["facts"]["default_margin_pct"], 22)
        revs = get_revisions("biz-a")
        self.assertGreaterEqual(len(revs), 2)

        # Tenant isolation
        self.assertEqual(get_profile("biz-b")["facts"], {})
        self.assertEqual(get_revisions("biz-b"), [])

    def test_authoritative_consent_revocation_blocks_actions(self) -> None:
        set_consent_revoked("biz-revoked", True)
        # Even if client passes consent_granted=True, backend revocation blocks it
        with self.assertRaises(HTTPException) as ctx:
            propose_draft_action("create_draft_bill", {"amount": 100}, True, "biz-revoked")
        self.assertEqual(ctx.exception.status_code, 403)

        # Re-enabling consent restores draft proposal
        set_consent_revoked("biz-revoked", False)
        res = propose_draft_action("create_draft_bill", {"amount": 100}, True, "biz-revoked")
        self.assertEqual(res["status"], "draft_proposed")

    def test_project_estimate_exact_minor_units_and_isolation(self) -> None:
        created = record_project_estimate(
            "biz-p1",
            "Warehouse Retrofit",
            labour=1000.50,
            materials=2000.00,
            contingency_pct=10.0,
            quoted_price=4500.00,
        )
        # base = 300050 paise, contingency 10% = 30005 paise, total = 330055 paise
        self.assertEqual(created["estimated_cost_minor"], 330055)
        self.assertEqual(created["quoted_price_minor"], 450000)
        self.assertEqual(len(list_project_estimates("biz-p1")), 1)
        self.assertEqual(len(list_project_estimates("biz-p2")), 0)

    def test_usage_persistence_idempotency_concurrency_and_fail_closed(self) -> None:
        tracker1 = UsageTracker()
        tracker2 = UsageTracker()  # simulates process restart

        with mock.patch.dict(os.environ, {"VOUCH_DAILY_LLM_QUOTA": "20"}):
            self.assertEqual(
                tracker1.check_and_increment("biz-u1", "ca", idempotency_key="req-1", usage_date="2026-12-30"),
                1,
            )
            # Idempotent retry does not double-count
            self.assertEqual(
                tracker2.check_and_increment("biz-u1", "ca", idempotency_key="req-1", usage_date="2026-12-30"),
                1,
            )
            # Portal scoping: 'business' starts at 0
            self.assertEqual(tracker2.get_usage("biz-u1", "business", usage_date="2026-12-30")["used_today"], 0)
            # Date reset: next UTC day starts at 0
            self.assertEqual(tracker2.get_usage("biz-u1", "ca", usage_date="2026-12-31")["used_today"], 0)

            # Concurrent atomic updates
            def bump(idx: int) -> int:
                return tracker2.check_and_increment(
                    "biz-conc", "business", idempotency_key=f"c-{idx}", usage_date="2026-12-30"
                )

            with ThreadPoolExecutor(max_workers=5) as pool:
                list(pool.map(bump, range(8)))
            self.assertEqual(tracker1.get_usage("biz-conc", "business", usage_date="2026-12-30")["used_today"], 8)

        # Fail closed (503) if DB path is unreadable/missing table
        broken_path = Path(self._tmp.name) / "nonexistent.db"
        with mock.patch.object(db, "DB_PATH", broken_path):
            with self.assertRaises(HTTPException) as ctx:
                tracker1.check_and_increment("biz-fail", "business")
            self.assertEqual(ctx.exception.status_code, 503)

    def test_persistent_alert_dedup_ack_and_resolve(self) -> None:
        raw = evaluate_alerts(
            "biz-al",
            {
                "overdue_bills": 2,
                "overdue_receivables": 1,
                "upcoming_milestones_due_7d": 1,
                "budget_deviation_pct": 20.0,
                "expected_vs_actual_margin_gap_pct": -8.0,
            },
        )
        self.assertEqual(len(raw), 5)

        first = record_alerts("biz-al", raw)
        second = record_alerts("biz-al", raw)
        self.assertEqual(len(first), 5)
        self.assertEqual(second[0]["occurrences"], 2)

        alert_id = first[0]["id"]
        # Cross-tenant ack/resolve fails
        self.assertIsNone(acknowledge_alert("biz-other", alert_id, "user-x"))
        self.assertIsNone(resolve_alert("biz-other", alert_id, "user-x"))

        acked = acknowledge_alert("biz-al", alert_id, "owner-1")
        self.assertEqual(acked["status"], "acknowledged")
        resolved = resolve_alert("biz-al", alert_id, "owner-1")
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(len(list_alerts("biz-al", status="resolved")), 1)

    def test_proactive_job_idempotency_and_retries(self) -> None:
        ctx = AuthContext(user_id="u1", business_id="biz-j", permissions={"ai:read"})
        calls = {"n": 0}

        def flaky(biz_id: str, metrics: dict):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient glitch")
            return evaluate_alerts(biz_id, metrics)

        res1 = run_monitoring_job(
            ctx, {"overdue_bills": 1}, "job-key-1", consent_granted=True, max_retries=2, evaluator=flaky
        )
        self.assertEqual(res1.status, "completed")
        self.assertEqual(res1.attempts, 2)
        self.assertFalse(res1.reused)

        # Second call with same idempotency_key reuses stored result
        res2 = run_monitoring_job(
            ctx, {"overdue_bills": 1}, "job-key-1", consent_granted=True, max_retries=2, evaluator=flaky
        )
        self.assertTrue(res2.reused)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(get_job("biz-j", "job-key-1")["status"], "completed")

        # Revoked consent blocks job even with consent_granted=True
        set_consent_revoked("biz-j", True)
        with self.assertRaises(HTTPException) as exc:
            run_monitoring_job(ctx, {"overdue_bills": 1}, "job-key-2", consent_granted=True)
        self.assertEqual(exc.exception.status_code, 403)

    def test_vouch_envelope_exact_money_and_incomplete_data(self) -> None:
        self.assertEqual(MoneyValue.from_major("1180.50", "INR").minor_units, 118050)
        with self.assertRaises(VouchIntegrationError):
            MoneyValue.from_major(True)

        # Incomplete paginated data must NOT produce a full total
        inc_env = parse_envelope(
            "purchase_bills",
            "biz-1",
            {
                "business_id": "biz-1",
                "records": [{"amount_minor": 1000}],
                "is_complete": False,
                "next_cursor": "abc",
                "is_stale": False,
            },
        )
        res_inc = safe_sum_minor_units(inc_env, "amount_minor")
        self.assertEqual(res_inc["status"], "incomplete")
        self.assertIsNone(res_inc["total_minor"])

        # Stale snapshot must NOT produce a full total
        stale_env = parse_envelope(
            "purchase_bills",
            "biz-1",
            {
                "business_id": "biz-1",
                "records": [{"amount_minor": 1000}],
                "is_complete": True,
                "next_cursor": None,
                "is_stale": True,
            },
        )
        res_stale = safe_sum_minor_units(stale_env, "amount_minor")
        self.assertEqual(res_stale["status"], "stale")
        self.assertIsNone(res_stale["total_minor"])

        # Unavailable data returns explicit status
        unavail_env = parse_envelope(
            "trial_balance",
            "biz-1",
            {"business_id": "biz-1", "unavailable_reason": "not_exposed_yet"},
        )
        res_un = safe_sum_minor_units(unavail_env, "amount_minor")
        self.assertEqual(res_un["status"], "unavailable")

        # Null monetary value prevents certifying an authoritative total
        null_env = parse_envelope(
            "purchase_bills",
            "biz-1",
            {
                "business_id": "biz-1",
                "records": [{"amount_minor": 1000}, {"amount_minor": 2500}, {"amount_minor": None}],
                "is_complete": True,
                "as_of": "2026-12-30T04:00:00Z",
                "is_stale": False,
            },
        )
        res_null = safe_sum_minor_units(null_env, "amount_minor")
        self.assertEqual(res_null["status"], "incomplete")
        self.assertIsNone(res_null["total_minor"])
        self.assertEqual(res_null["missing_values"], 1)

        # Complete exact integer minor units sum cleanly when no values are missing
        ok_env = parse_envelope(
            "purchase_bills",
            "biz-1",
            {
                "business_id": "biz-1",
                "records": [{"amount_minor": 1000}, {"amount_minor": 2500}],
                "is_complete": True,
                "as_of": "2026-12-30T04:00:00Z",
                "is_stale": False,
            },
        )
        res_ok = safe_sum_minor_units(ok_env, "amount_minor")
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["total_minor"], 3500)

        # Float values are rejected to preserve exactness
        bad_env = parse_envelope("purchase_bills", "biz-1", [{"amount_minor": 10.5}])
        with self.assertRaises(VouchIntegrationError):
            safe_sum_minor_units(bad_env, "amount_minor")


if __name__ == "__main__":
    unittest.main()
