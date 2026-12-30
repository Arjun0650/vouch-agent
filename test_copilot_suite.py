import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
from fastapi import HTTPException

import db
from backend.data.vouch_adapter import VouchAPISource, VouchIntegrationError
from backend.database.schema import init_dashboard_schema
from backend.services.actions import propose_draft_action
from backend.services.business_profile import get_profile, update_profile
from backend.services.intelligence import (
    customer_concentration,
    profit_and_loss_summary,
    quotation_variance,
)
from backend.services.model_router import select_model
from backend.services.monitoring import evaluate_alerts
from backend.services.portal import normalize_portal
from backend.services.usage import UsageTracker


class CopilotSuiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "suite_test.db"
        db.init_db()
        init_dashboard_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        self._tmp.cleanup()

    def test_usage_quota_enforced(self) -> None:
        tracker = UsageTracker()
        with mock.patch.dict(os.environ, {"VOUCH_DAILY_LLM_QUOTA": "2"}):
            self.assertEqual(tracker.check_and_increment("biz-1"), 1)
            self.assertEqual(tracker.check_and_increment("biz-1"), 2)
            with self.assertRaises(HTTPException) as ctx:
                tracker.check_and_increment("biz-1")
            self.assertEqual(ctx.exception.status_code, 429)

    def test_model_router(self) -> None:
        self.assertEqual(select_model("simple").provider, "local")
        self.assertEqual(select_model("complex").tier, "complex")

    def test_vouch_adapter_fails_closed_when_unconfigured(self) -> None:
        adapter = VouchAPISource()
        with mock.patch.dict(os.environ, {"VOUCH_API_BASE_URL": ""}):
            with self.assertRaises(VouchIntegrationError):
                adapter.load_entity("purchase_bills", "biz-1")

    def test_business_profile_isolation(self) -> None:
        update_profile("biz-x", {"currency": "INR"})
        self.assertEqual(get_profile("biz-x")["preferences"]["currency"], "INR")
        self.assertEqual(get_profile("biz-y")["preferences"], {})

    def test_financial_intelligence_calculations(self) -> None:
        df = pd.DataFrame([
            {"type": "revenue", "amount": 100000},
            {"type": "expense", "amount": 40000},
        ])
        pnl = profit_and_loss_summary(df)
        self.assertEqual(pnl["net_profit"], 60000.0)
        self.assertEqual(pnl["margin_pct"], 60.0)

        cust_df = pd.DataFrame([
            {"customer": "A", "amount": 750},
            {"customer": "B", "amount": 250},
        ])
        top = customer_concentration(cust_df)
        self.assertEqual(top[0]["entity"], "A")
        self.assertEqual(top[0]["share_pct"], 75.0)

        q_df = pd.DataFrame([{"quoted_amount": 1000, "actual_amount": 1200}])
        var = quotation_variance(q_df)
        self.assertEqual(var["variance"], 200.0)

    def test_monitoring_alerts(self) -> None:
        alerts = evaluate_alerts("biz-1", {"overdue_bills": 2, "cash_runway_days": 15, "spend_change_pct": 30})
        self.assertEqual(len(alerts), 3)

    def test_controlled_actions_require_consent_and_block_payments(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            propose_draft_action("pay_invoice", {}, True, "biz-1")
        self.assertEqual(ctx.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx2:
            propose_draft_action("create_draft_bill", {"amount": 500}, False, "biz-1")
        self.assertEqual(ctx2.exception.status_code, 403)

        res = propose_draft_action("create_draft_bill", {"amount": 500}, True, "biz-1")
        self.assertEqual(res["status"], "draft_proposed")
        self.assertTrue(res["requires_final_approval_in_vouch"])

    def test_portal_normalization(self) -> None:
        self.assertEqual(normalize_portal("ca"), "ca")
        self.assertEqual(normalize_portal("company"), "company")
        self.assertEqual(normalize_portal("accountant"), "ca")
        self.assertEqual(normalize_portal("unknown"), "business")


if __name__ == "__main__":
    unittest.main()
