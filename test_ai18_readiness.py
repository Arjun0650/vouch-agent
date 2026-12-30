"""AI-18 readiness tests: Gemini-first model router, intelligence, and Cortex Lock.

Uses isolated temporary SQLite databases and mocked transports only.
Zero live provider calls, zero dependency installs, zero operational DB changes.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

import db
from backend.database.schema import init_dashboard_schema
from backend.services.consent import require_scoped_consent, set_consent_record
from backend.services.intelligence import (
    break_even_analysis,
    milestone_summary,
    project_profitability_comparison,
    working_capital_analysis,
)
from backend.services.model_router import (
    classify_model_error,
    estimate_tokens,
    invoke_routed_model,
    select_model,
)
from backend.services.portal import portal_has_capability, require_portal_capability


class AI18ReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._old_hs = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "ai18_test.db"
        db.init_db()
        init_dashboard_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        if self._old_hs is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hs
        self._tmp.cleanup()

    def test_gemini_first_model_routing_and_future_extensions(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            simple = select_model("simple")
            self.assertEqual(simple.provider, "local")
            self.assertEqual(simple.max_retries, 0)

            lite = select_model("lightweight")
            self.assertEqual(lite.provider, "gemini")
            self.assertEqual(lite.model, "gemini-2.5-flash-lite")

            primary = select_model("complex")
            self.assertEqual(primary.provider, "gemini")
            self.assertEqual(primary.model, "gemini-2.5-flash")

            embed = select_model("embedding")
            self.assertEqual(embed.provider, "gemini")
            self.assertEqual(embed.model, "gemini-embedding-001")

            for future in ("gemini_live", "gemma", "claude", "bedrock"):
                sel = select_model("complex", requested_provider=future)
                self.assertFalse(sel.available)

    def test_mocked_invocation_retries_classification_and_consent(self) -> None:
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd1234"), 2)

        # Error classification
        self.assertEqual(classify_model_error(TimeoutError("slow")), ("timeout", True))
        self.assertEqual(classify_model_error(RuntimeError("HTTP 429 rate limit")), ("rate_limit", True))
        self.assertEqual(classify_model_error(RuntimeError("HTTP 401 unauthorized")), ("auth_error", False))
        self.assertEqual(classify_model_error(RuntimeError("HTTP 400 invalid")), ("invalid_request", False))

        # No transport -> unavailable
        unavail = invoke_routed_model("complex", "Hello")
        self.assertEqual(unavail.status, "unavailable")

        # Future disabled provider -> unavailable
        gated = invoke_routed_model("complex", "Hello", requested_provider="claude", transport=lambda s, p: "ok")
        self.assertEqual(gated.status, "unavailable")

        # Retryable timeout succeeds on attempt 2
        calls = {"n": 0}

        def flaky(sel, prompt):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("timeout")
            return "verified response"

        ok = invoke_routed_model("lightweight", "Classify this", transport=flaky)
        self.assertEqual(ok.status, "ok")
        self.assertEqual(ok.attempts, 2)
        self.assertEqual(ok.content, "verified response")

        # Non-retryable auth error stops after 1 attempt
        auth_fail = invoke_routed_model(
            "complex", "Hi", transport=lambda s, p: (_ for _ in ()).throw(RuntimeError("HTTP 401"))
        )
        self.assertEqual(auth_fail.status, "auth_error")
        self.assertEqual(auth_fail.attempts, 1)
        self.assertFalse(auth_fail.retryable)

        # Consent required fails closed when unknown or revoked
        with self.assertRaises(HTTPException) as ctx:
            invoke_routed_model("complex", "Hi", business_id="biz-m", require_consent=True, transport=lambda s, p: "ok")
        self.assertEqual(ctx.exception.status_code, 403)

        set_consent_record("biz-m", "external_llm", "granted", expires_at="2099-01-01 00:00:00")
        consented = invoke_routed_model("complex", "Hi", business_id="biz-m", require_consent=True, transport=lambda s, p: "ok")
        self.assertEqual(consented.status, "ok")

    def test_deterministic_financial_helpers_ai18(self) -> None:
        be = break_even_analysis(100000, 500, 300)
        self.assertEqual(be["record_type"], "estimate")
        self.assertTrue(be["achievable"])
        self.assertEqual(be["break_even_units"], 500)
        self.assertEqual(be["break_even_revenue_minor"], 250000)

        be_no = break_even_analysis(100000, 200, 300)
        self.assertFalse(be_no["achievable"])
        self.assertIsNone(be_no["break_even_units"])

        wc = working_capital_analysis(500000, 200000, 100000)
        self.assertEqual(wc["net_working_capital_minor"], 300000)
        self.assertEqual(wc["current_ratio"], 2.5)
        self.assertEqual(wc["runway_months"], 3.0)
        self.assertTrue(wc["healthy"])

        prof = project_profitability_comparison(1000000, 700000, 800000)
        self.assertEqual(prof["record_type"], "estimate_vs_actual")
        self.assertEqual(prof["cost_variance_minor"], 100000)
        self.assertTrue(prof["over_budget"])
        self.assertEqual(prof["actual_margin_pct"], 20.0)

        ms = milestone_summary([
            {"status": "paid", "amount_minor": 400000},
            {"status": "pending", "amount_minor": 600000},
            {"status": "pending", "amount_minor": None},
        ])
        self.assertEqual(ms["total_minor"], 1000000)
        self.assertEqual(ms["paid_minor"], 400000)
        self.assertEqual(ms["pending_minor"], 600000)
        self.assertEqual(ms["excluded_missing"], 1)

        with self.assertRaises(ValueError):
            milestone_summary([{"status": "paid", "amount_minor": True}])

    def test_cortex_lock_four_portal_boundaries(self) -> None:
        self.assertTrue(portal_has_capability("business", "project_feasibility"))
        self.assertTrue(portal_has_capability("company", "budget_monitoring"))
        self.assertTrue(portal_has_capability("ca", "compliance_assistance"))
        self.assertTrue(portal_has_capability("admin", "ai_usage_metrics"))
        self.assertFalse(portal_has_capability("admin", "financial_guidance"))
        self.assertFalse(portal_has_capability("admin", "draft_actions"))
        with self.assertRaises(HTTPException) as ctx:
            require_portal_capability("admin", "budget_monitoring")
        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
