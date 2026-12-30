"""AI-19 & AI-20 offline integration tests: authenticated transport, 4-portal journeys, and Gemini adapters.

Uses isolated temporary SQLite databases, synthetic fixtures, and mocked transports only.
Zero live HTTP calls, zero real provider credentials, zero operational DB changes.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

import db
from backend.auth import AuthContext
from backend.data.authenticated_transport import (
    AuthenticatedTransportConfig,
    AuthenticatedVouchTransport,
)
from backend.data.batch4e_contract import AuthoritativeConsentUnavailableError
from backend.database.schema import init_dashboard_schema
from backend.services.consent import set_consent_record
from backend.services.gemini_adapters import (
    FreeTierDataPolicyError,
    GeminiEmbeddingAdapter,
    GeminiFlashAdapter,
    GeminiFlashLiteAdapter,
    configured_gemini_model,
    estimate_cost_usd,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "batch4e_contract.json"


class _MockHTTPResponse:
    def __init__(self, body: dict, status_code: int = 200) -> None:
        self._body = body
        self.status_code = status_code

    def json(self) -> dict:
        return self._body


class _MockHTTPClient:
    def __init__(self, responses: list[_MockHTTPResponse] | None = None, error: Exception | None = None) -> None:
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[tuple[str, dict, dict]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url: str, json: dict, headers: dict):
        self.calls.append((url, json, headers))
        if self._error is not None:
            raise self._error
        return self._responses.pop(0)


class AI19AndAI20Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        self._old_db = db.DB_PATH
        self._old_env = {
            k: os.environ.get(k)
            for k in ("HINDSIGHT_API_KEY", "GEMINI_API_KEY", "GEMINI_TIER", "GEMINI_FLASH_MODEL")
        }
        os.environ["HINDSIGHT_API_KEY"] = ""
        os.environ["GEMINI_API_KEY"] = "synthetic-server-only-key"
        os.environ["GEMINI_TIER"] = "paid"
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "ai19_ai20.db"
        db.init_db()
        init_dashboard_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _make_transport(self, http_client: _MockHTTPClient, *, consent=True, quota=True):
        cfg = AuthenticatedTransportConfig(
            "https://mock-vouch.local",
            consent_checker=(lambda ctx, scope: consent) if consent is not None else None,
            quota_checker=(lambda ctx, scope: quota) if quota is not None else None,
            client_factory=lambda: http_client,
        )
        return AuthenticatedVouchTransport(cfg)

    def test_four_portal_authenticated_journeys(self) -> None:
        # 1. Business portal financial read + draft quotation/estimate
        read_body = json.loads(json.dumps(self.fixture["readResponse"]["body"]))
        read_body["metadata"]["businessId"] = "biz-1"
        draft_body = self.fixture["draftExpected"]["body"]
        http_biz = _MockHTTPClient([_MockHTTPResponse(read_body), _MockHTTPResponse(draft_body)])
        tr_biz = self._make_transport(http_biz)
        ctx_biz = AuthContext(user_id="owner-1", business_id="biz-1", portal="business", permissions={"*"})
        r1 = tr_biz.financial_read(
            ctx_biz,
            "tok-biz",
            "projects",
            2,
            now_ms=self.fixture["clock"]["nowMs"],
            max_age_ms=self.fixture["clock"]["maxAgeMs"],
        )
        self.assertTrue(r1.ok)
        self.assertEqual(http_biz.calls[0][2]["X-Portal"], "business")

        d1 = tr_biz.prepare_draft(ctx_biz, "tok-biz", self.fixture["draftRequest"])
        self.assertTrue(d1.ok)
        self.assertEqual(d1.body["data"]["actionKind"], "project_estimate")

        # 2. Company portal financial read (unavailable bank_transactions)
        http_co = _MockHTTPClient([_MockHTTPResponse(self.fixture["unavailableResourceExamples"][0]["body"], 503)])
        tr_co = self._make_transport(http_co)
        ctx_co = AuthContext(user_id="fin-1", business_id="comp-1", portal="company", permissions={"*"})
        r2 = tr_co.financial_read(ctx_co, "tok-co", "bank_transactions", 10)
        self.assertFalse(r2.ok)
        self.assertEqual(r2.status_code, 503)
        self.assertEqual(r2.error_code, "source_unavailable")

        # 3. CA portal requires engagement_id
        http_ca = _MockHTTPClient([_MockHTTPResponse(read_body)])
        tr_ca = self._make_transport(http_ca)
        ctx_ca = AuthContext(user_id="ca-1", business_id="biz-1", portal="ca", permissions={"*"})
        with self.assertRaises(HTTPException) as ctx_err:
            tr_ca.financial_read(ctx_ca, "tok-ca", "projects", 2)
        self.assertEqual(ctx_err.exception.status_code, 403)
        r3 = tr_ca.financial_read(
            ctx_ca,
            "tok-ca",
            "projects",
            2,
            engagement_id="eng-77",
            now_ms=self.fixture["clock"]["nowMs"],
            max_age_ms=self.fixture["clock"]["maxAgeMs"],
        )
        self.assertTrue(r3.ok)
        self.assertEqual(http_ca.calls[0][2]["X-Engagement-Id"], "eng-77")

        # 4. Admin portal denied customer financial reads
        http_adm = _MockHTTPClient([])
        tr_adm = self._make_transport(http_adm)
        ctx_adm = AuthContext(user_id="adm-1", business_id="platform", portal="admin", permissions={"*"})
        with self.assertRaises(HTTPException) as adm_err:
            tr_adm.financial_read(ctx_adm, "tok-adm", "projects", 2)
        self.assertEqual(adm_err.exception.status_code, 403)

    def test_transport_consent_quota_timeout_cancel_and_cross_tenant(self) -> None:
        ctx = AuthContext(user_id="u1", business_id="biz-a", portal="business", permissions={"*"})
        # Missing consent authority fails closed
        with self.assertRaises(AuthoritativeConsentUnavailableError):
            self._make_transport(_MockHTTPClient([]), consent=None).financial_read(ctx, "tok", "projects", 1)

        # Revoked consent -> 403
        with self.assertRaises(HTTPException) as c_err:
            self._make_transport(_MockHTTPClient([]), consent=False).financial_read(ctx, "tok", "projects", 1)
        self.assertEqual(c_err.exception.status_code, 403)

        # Quota unavailable -> 503; exceeded -> 429
        with self.assertRaises(HTTPException) as q_unavail:
            self._make_transport(_MockHTTPClient([]), quota=None).financial_read(ctx, "tok", "projects", 1)
        self.assertEqual(q_unavail.exception.status_code, 503)
        with self.assertRaises(HTTPException) as q_429:
            self._make_transport(_MockHTTPClient([]), quota=False).financial_read(ctx, "tok", "projects", 1)
        self.assertEqual(q_429.exception.status_code, 429)

        # Cancelled -> 499
        c_res = self._make_transport(_MockHTTPClient([])).financial_read(ctx, "tok", "projects", 1, cancelled=True)
        self.assertEqual(c_res.status_code, 499)
        self.assertEqual(c_res.error_code, "cancelled")

        # Timeout -> 504 retryable
        t_res = self._make_transport(_MockHTTPClient(error=TimeoutError("slow"))).financial_read(ctx, "tok", "projects", 1)
        self.assertEqual(t_res.status_code, 504)
        self.assertTrue(t_res.retryable)

        # Cross-tenant mismatch in response raises ContractValidationError
        other_body = json.loads(json.dumps(self.fixture["readResponse"]["body"]))
        other_body["metadata"]["businessId"] = "biz-OTHER"
        with self.assertRaises(Exception):
            self._make_transport(_MockHTTPClient([_MockHTTPResponse(other_body)])).financial_read(ctx, "tok", "projects", 2)

    def test_gemini_adapters_configurable_streaming_redaction_and_free_tier_policy(self) -> None:
        with mock.patch.dict(os.environ, {"GEMINI_FLASH_MODEL": "gemini-custom-flash"}):
            self.assertEqual(configured_gemini_model("flash"), "gemini-custom-flash")

        set_consent_record("biz-g", "external_llm", "granted", expires_at="2099-01-01 00:00:00")

        # Flash-Lite with PAN redaction and cost estimation
        captured = {}

        def fake_lite(payload):
            captured.update(payload)
            return {"text": "invoice"}

        lite = GeminiFlashLiteAdapter(transport=fake_lite)
        res_lite = lite.generate("Classify PAN ABCDE1234F", business_id="biz-g", contains_financial_data=True)
        self.assertEqual(res_lite.status, "ok")
        self.assertNotIn("ABCDE1234F", captured["prompt"])
        self.assertGreater(estimate_cost_usd("gemini-2.5-flash-lite", 1000, 500), 0.0)

        # Flash structured output + streaming
        flash = GeminiFlashAdapter(transport=lambda p: {"structured": {"intent": "summary"}})
        res_flash = flash.generate("Summarize", business_id="biz-g", response_schema={"type": "object"})
        self.assertEqual(res_flash.structured, {"intent": "summary"})

        res_stream = flash.stream(
            "Stream analysis",
            stream_transport=lambda p: ["Hello ", "Vouch"],
            business_id="biz-g",
        )
        self.assertEqual(res_stream.content, "Hello Vouch")
        self.assertEqual(res_stream.chunks, ["Hello ", "Vouch"])

        # Embeddings
        embed = GeminiEmbeddingAdapter(transport=lambda p: {"embedding": [0.1, 0.2, 0.3]})
        res_emb = embed.embed("Vendor ABC Traders", business_id="biz-g")
        self.assertEqual(res_emb.embedding, [0.1, 0.2, 0.3])

        # Free tier MUST block real customer financial data
        with mock.patch.dict(os.environ, {"GEMINI_TIER": "free"}):
            with self.assertRaises(FreeTierDataPolicyError):
                flash.generate("Revenue report", business_id="biz-g", contains_financial_data=True)

        # Missing server key -> unavailable (fail closed)
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            res_nokey = lite.generate("Hi", business_id="biz-g")
            self.assertEqual(res_nokey.status, "unavailable")
            self.assertEqual(res_nokey.error_code, "missing_server_key")


if __name__ == "__main__":
    unittest.main()
