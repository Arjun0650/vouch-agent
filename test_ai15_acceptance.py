"""AI-15 offline integration acceptance, four-portal journeys, security, and benchmarks.

Uses isolated temporary SQLite databases and mocked HTTP/external providers only.
Zero live credentials, zero network calls, zero operational DB modifications.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
from fastapi import HTTPException
from fastapi.testclient import TestClient

import db
import main
from backend.auth import AuthContext, encode_jwt
from backend.data.vouch_adapter import (
    VouchAPISource,
    VouchIntegrationError,
    safe_sum_minor_units,
)
from backend.database.schema import init_dashboard_schema
from backend.services.business_profile import update_profile
from backend.services.consent import set_consent_record
from backend.services.intelligence import (
    customer_payment_reliability,
    project_feasibility,
)
from backend.services.monitoring import evaluate_alerts, record_alerts
from backend.services.portal import portal_has_capability, require_portal_capability
from backend.services.proactive_jobs import claim_job, run_monitoring_job
from backend.services.processing import extract_document_draft
from backend.services.usage import UsageTracker


class _FakeHTTPResponse:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _FakeHTTPClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, headers=None, params=None):
        self.calls.append((url, headers, params))
        return self._responses.pop(0)


class AI15AcceptanceTests(unittest.TestCase):
    JWT_SECRET = "synthetic-ai15-test-key"

    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._old_env = {
            k: os.environ.get(k)
            for k in (
                "HINDSIGHT_API_KEY",
                "LLM_API_KEY",
                "LLM_BASE_URL",
                "VOUCH_AUTH_ENABLED",
                "VOUCH_AUTH_MODE",
                "VOUCH_JWT_SECRET",
                "VOUCH_API_BASE_URL",
            )
        }
        os.environ["HINDSIGHT_API_KEY"] = ""
        os.environ["LLM_API_KEY"] = ""
        os.environ["LLM_BASE_URL"] = ""
        os.environ["VOUCH_AUTH_ENABLED"] = "true"
        os.environ["VOUCH_AUTH_MODE"] = "hs256_dev"
        os.environ["VOUCH_JWT_SECRET"] = self.JWT_SECRET
        os.environ["VOUCH_API_BASE_URL"] = "https://mock-vouch.local"

        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "ai15_acceptance.db"
        db.init_db()
        init_dashboard_schema()
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        db.DB_PATH = self._old_db
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _auth_headers(self, business_id: str, portal: str, user_id: str = "u-1", permissions=None):
        token = encode_jwt(
            {
                "sub": user_id,
                "business_id": business_id,
                "role": portal,
                "portal": portal,
                "permissions": permissions
                if permissions is not None
                else ["ai:read", "ai:chat", "datasets:read", "datasets:write"],
                "exp": time.time() + 3600,
            },
            self.JWT_SECRET,
        )
        return {"Authorization": f"Bearer {token}"}

    # ------------------------------------------------------------------ #
    # 1. Offline integration simulation (mocked main Vouch HTTP API)
    # ------------------------------------------------------------------ #
    def test_mocked_vouch_api_envelope_simulation(self) -> None:
        fake = _FakeHTTPClient(
            [
                _FakeHTTPResponse(
                    {
                        "business_id": "biz-sim",
                        "entity_type": "purchase_bills",
                        "records": [{"bill_id": "B1", "amount_minor": 150000}],
                        "as_of": "2026-12-30T04:00:00Z",
                        "is_stale": False,
                        "is_complete": False,
                        "page": 1,
                        "next_cursor": "cursor-2",
                        "total_available": 2,
                        "unavailable_reason": None,
                    }
                ),
                _FakeHTTPResponse(
                    {
                        "business_id": "biz-sim",
                        "entity_type": "purchase_bills",
                        "records": [
                            {"bill_id": "B1", "amount_minor": 150000},
                            {"bill_id": "B2", "amount_minor": 250000},
                        ],
                        "as_of": "2026-12-30T04:00:00Z",
                        "is_stale": False,
                        "is_complete": True,
                        "page": 1,
                        "next_cursor": None,
                        "total_available": 2,
                        "unavailable_reason": None,
                    }
                ),
                _FakeHTTPResponse(
                    {
                        "business_id": "biz-sim",
                        "entity_type": "cash_flow",
                        "records": [],
                        "unavailable_reason": "pending_main_app_release",
                    }
                ),
            ]
        )
        adapter = VouchAPISource()
        with mock.patch("backend.data.vouch_adapter.httpx.Client", return_value=fake):
            env_partial = adapter.fetch_envelope("purchase_bills", "biz-sim", auth_token="tok")
            self.assertEqual(safe_sum_minor_units(env_partial, "amount_minor")["status"], "incomplete")

            env_full = adapter.fetch_envelope("purchase_bills", "biz-sim", auth_token="tok")
            res_full = safe_sum_minor_units(env_full, "amount_minor")
            self.assertEqual(res_full["status"], "ok")
            self.assertEqual(res_full["total_minor"], 400000)

            with self.assertRaises(VouchIntegrationError):
                adapter.load_entity("cash_flow", "biz-sim", auth_token="tok")

    # ------------------------------------------------------------------ #
    # 2. Four-portal intelligence journeys
    # ------------------------------------------------------------------ #
    def test_business_portal_journey(self) -> None:
        hdrs = self._auth_headers("biz-101", "business", "owner-101")
        p = self.client.post(
            "/copilot/profile",
            json={"preferences": {"currency": "INR"}, "section": "preferences", "confirmed": True},
            headers=hdrs,
        )
        self.assertEqual(p.status_code, 200)

        est = self.client.post(
            "/copilot/projects/estimates",
            json={
                "project_name": "Solar Canopy",
                "labour": 20000,
                "materials": 50000,
                "contingency_pct": 10,
                "quoted_price": 100000,
            },
            headers=hdrs,
        )
        self.assertEqual(est.status_code, 201)
        self.assertEqual(est.json()["estimated_cost_minor"], 7700000)

        feas = project_feasibility(77000, 100000, 90000, min_margin_pct=15)
        self.assertTrue(feas["recommended"])

        rel = customer_payment_reliability(
            pd.DataFrame([{"customer": "Client A", "days_overdue": 1}])
        )
        self.assertEqual(rel[0]["tier"], "reliable")

        # Draft quotation allowed only with explicit consent
        denied = self.client.post(
            "/copilot/actions/propose",
            json={"action_type": "create_draft_quotation", "payload": {"project": "Solar Canopy"}, "consent_granted": False},
            headers=hdrs,
        )
        self.assertEqual(denied.status_code, 403)
        ok = self.client.post(
            "/copilot/actions/propose",
            json={"action_type": "create_draft_quotation", "payload": {"project": "Solar Canopy"}, "consent_granted": True},
            headers=hdrs,
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["requires_final_approval_in_vouch"])

        # Revoking consent overrides client consent_granted=True
        self.client.post("/copilot/consent", json={"revoked": True}, headers=hdrs)
        blocked = self.client.post(
            "/copilot/actions/propose",
            json={"action_type": "create_draft_quotation", "payload": {"project": "Solar Canopy"}, "consent_granted": True},
            headers=hdrs,
        )
        self.assertEqual(blocked.status_code, 403)

    def test_company_portal_journey(self) -> None:
        hdrs = self._auth_headers("comp-202", "company", "fin-202")
        ev = self.client.post(
            "/copilot/alerts/evaluate",
            json={
                "overdue_bills": 3,
                "budget_deviation_pct": 18.0,
                "project_overrun_pct": 14.0,
                "persist": True,
            },
            headers=hdrs,
        )
        self.assertEqual(ev.status_code, 200)
        alerts = ev.json()["alerts"]
        self.assertEqual(len(alerts), 3)

        alert_id = alerts[0]["id"]
        ack = self.client.post(f"/copilot/alerts/{alert_id}/acknowledge", headers=hdrs)
        self.assertEqual(ack.status_code, 200)
        self.assertEqual(ack.json()["status"], "acknowledged")
        res = self.client.post(f"/copilot/alerts/{alert_id}/resolve", headers=hdrs)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "resolved")

        # Monitoring job idempotency
        ctx = AuthContext(user_id="fin-202", business_id="comp-202", portal="company", permissions={"ai:read"})
        j1 = run_monitoring_job(ctx, {"overdue_bills": 1}, "comp-job-1", consent_granted=True)
        j2 = run_monitoring_job(ctx, {"overdue_bills": 1}, "comp-job-1", consent_granted=True)
        self.assertFalse(j1.reused)
        self.assertTrue(j2.reused)

    def test_ca_portal_journey_and_tenant_isolation(self) -> None:
        ca_hdrs = self._auth_headers("client-303", "ca", "ca-user-1")
        other_hdrs = self._auth_headers("client-999", "ca", "ca-user-2")

        set_consent_record("client-303", "document_processing", "granted", expires_at="2099-01-01 00:00:00")
        doc = extract_document_draft(
            "client-303",
            "ca",
            "gst_inv.pdf",
            "application/pdf",
            b"%PDF-1.4 synthetic",
            extractor=lambda f, m, d: {"vendor": "ABC Traders", "tax_id": "ABCDE1234F"},
            idempotency_key="ca-doc-1",
        )
        self.assertEqual(doc.status, "draft_extracted")
        self.assertNotIn("ABCDE1234F", doc.fields["tax_id"])

        # Profile revision audit isolated to client-303
        self.client.post(
            "/copilot/profile",
            json={"preferences": {"gst_cycle": "monthly"}, "section": "facts"},
            headers=ca_hdrs,
        )
        revs_own = self.client.get("/copilot/profile/revisions", headers=ca_hdrs).json()["revisions"]
        revs_other = self.client.get("/copilot/profile/revisions", headers=other_hdrs).json()["revisions"]
        self.assertGreaterEqual(len(revs_own), 1)
        self.assertEqual(revs_other, [])

    def test_admin_portal_scoped_boundary(self) -> None:
        admin_hdrs = self._auth_headers("platform-admin", "admin", "adm-1", permissions=["ai:read"])
        usage = self.client.get("/copilot/usage", headers=admin_hdrs)
        self.assertEqual(usage.status_code, 200)
        self.assertEqual(usage.json()["portal"], "admin")

        self.assertTrue(portal_has_capability("admin", "service_health"))
        self.assertFalse(portal_has_capability("admin", "financial_guidance"))
        with self.assertRaises(HTTPException) as ctx:
            require_portal_capability("admin", "project_feasibility")
        self.assertEqual(ctx.exception.status_code, 403)

    # ------------------------------------------------------------------ #
    # 3. Security acceptance
    # ------------------------------------------------------------------ #
    def test_security_rejects_bad_tokens_and_unauthorized_actions(self) -> None:
        # Unauthenticated
        self.assertEqual(self.client.get("/copilot/profile").status_code, 401)

        # Tampered signature
        good = self._auth_headers("biz-s", "business")["Authorization"]
        self.assertEqual(self.client.get("/copilot/profile", headers={"Authorization": good + "x"}).status_code, 401)

        # Disallowed autonomous payment action
        hdrs = self._auth_headers("biz-s", "business")
        pay = self.client.post(
            "/copilot/actions/propose",
            json={"action_type": "execute_bank_transfer", "payload": {}, "consent_granted": True},
            headers=hdrs,
        )
        self.assertEqual(pay.status_code, 400)

        # Missing write permission
        ro_hdrs = self._auth_headers("biz-s", "business", permissions=["ai:read"])
        self.assertEqual(
            self.client.post("/copilot/profile", json={"preferences": {}}, headers=ro_hdrs).status_code,
            403,
        )

    # ------------------------------------------------------------------ #
    # 4. Offline performance benchmarks (conservative deterministic bounds)
    # ------------------------------------------------------------------ #
    def test_offline_performance_benchmarks(self) -> None:
        t0 = time.perf_counter()
        update_profile("biz-perf", {"currency": "INR"})
        profile_ms = (time.perf_counter() - t0) * 1000.0

        tracker = UsageTracker()
        t1 = time.perf_counter()
        for i in range(25):
            tracker.check_and_increment("biz-perf", "business", idempotency_key=f"p-{i}")
        quota_ms = (time.perf_counter() - t1) * 1000.0

        t2 = time.perf_counter()
        alerts = evaluate_alerts("biz-perf", {"overdue_bills": 2, "cash_runway_days": 10})
        record_alerts("biz-perf", alerts)
        alert_ms = (time.perf_counter() - t2) * 1000.0

        t3 = time.perf_counter()
        claim_job("biz-perf", "bench-job-1", "w1")
        job_ms = (time.perf_counter() - t3) * 1000.0

        # Ensure generous CI-safe upper bounds (< 5s each) while measuring real latency
        self.assertLess(profile_ms, 5000.0)
        self.assertLess(quota_ms, 5000.0)
        self.assertLess(alert_ms, 5000.0)
        self.assertLess(job_ms, 5000.0)


if __name__ == "__main__":
    unittest.main()
