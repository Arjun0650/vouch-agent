"""Offline automated tests for the Vouch AI accounts-payable agent.

No live LLM calls are made. All HTTP and LLM interactions are mocked, and every
database test uses a temporary SQLite file so production data is untouched.

Run with:
    python -m unittest -v test_offline
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

import httpx

import agent
import db
import llm
import main
import memory

TEST_ENV: Dict[str, str] = {
    "LLM_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "LLM_API_KEY": "test-key-not-a-real-credential",
    "LLM_MODEL": "gemini-3.8-flash",
    "LLM_MAX_RETRIES": "0",
    "LLM_RETRY_BASE_DELAY": "0.001",
    "LLM_CONNECT_TIMEOUT": "2",
    "LLM_READ_TIMEOUT": "2",
    "LLM_WRITE_TIMEOUT": "2",
    "LLM_POOL_TIMEOUT": "2",
}


def completion(text: str) -> Dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ]
    }


def fake_response(status: int = 200, payload: Optional[Dict[str, Any]] = None, text: str = "") -> httpx.Response:
    request = httpx.Request("POST", "https://example.test/chat/completions")
    if payload is not None:
        return httpx.Response(status, json=payload, request=request)
    return httpx.Response(status, text=text, request=request)


class TempDBMixin:
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._original_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "test.db"
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self._original_db_path
        self._tmp.cleanup()


class TestLLMCommunication(unittest.TestCase):
    """LLM HTTP layer: retries, errors, config and parsing."""

    def _call(self, *, env_overrides: Optional[Dict[str, str]] = None, operation: str = "test"):
        env = dict(TEST_ENV)
        if env_overrides:
            env.update(env_overrides)
        with mock.patch.dict(os.environ, env, clear=False):
            return llm.call_llm("system", "user", operation=operation)

    # 1. Successful LLM response
    def test_successful_response(self) -> None:
        with mock.patch("llm._http_post", return_value=fake_response(payload=completion("hello"))) as post:
            result = self._call()
        self.assertEqual(result, "hello")
        call = post.call_args
        self.assertTrue(call.args[1].endswith("/v1beta/openai/chat/completions"))
        payload = call.args[3]
        self.assertEqual(payload["model"], "gemini-3.8-flash")
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(call.args[2]["Authorization"], "Bearer test-key-not-a-real-credential")

    # 2. LLM timeout
    def test_read_timeout_raises_timeout_error(self) -> None:
        with mock.patch("llm._http_post", side_effect=httpx.ReadTimeout("too slow")):
            with self.assertRaises(llm.LLMTimeoutError):
                self._call()

    # 3. Authentication failure is never retried
    def test_authentication_failure_not_retried(self) -> None:
        with mock.patch(
            "llm._http_post",
            return_value=fake_response(401, text="unauthorized"),
        ) as post:
            with self.assertRaises(llm.LLMAuthenticationError):
                self._call(env_overrides={"LLM_MAX_RETRIES": "3"})
        self.assertEqual(post.call_count, 1)

    # 4. Invalid JSON response
    def test_invalid_json_raises_response_error(self) -> None:
        with mock.patch("llm._http_post", return_value=fake_response(200, text="not json")):
            with self.assertRaises(llm.LLMResponseError):
                self._call()

    # 5. Empty model response
    def test_empty_content_raises_response_error(self) -> None:
        with mock.patch(
            "llm._http_post",
            return_value=fake_response(payload=completion("   ")),
        ):
            with self.assertRaises(llm.LLMResponseError):
                self._call()

    # Extra: 404 (bad model/endpoint) is never retried
    def test_404_not_retried(self) -> None:
        with mock.patch("llm._http_post", return_value=fake_response(404, text="missing")) as post:
            with self.assertRaises(llm.LLMInvalidRequestError):
                self._call(env_overrides={"LLM_MAX_RETRIES": "3"})
        self.assertEqual(post.call_count, 1)

    # Extra: bounded retry on rate limit, then success
    def test_rate_limit_retry_then_success(self) -> None:
        responses = [fake_response(429, text="slow down"), fake_response(payload=completion("ok"))]
        with mock.patch("llm._http_post", side_effect=responses) as post:
            result = self._call(
                env_overrides={"LLM_MAX_RETRIES": "2", "LLM_RETRY_BASE_DELAY": "0.001"}
            )
        self.assertEqual(result, "ok")
        self.assertEqual(post.call_count, 2)

    # Extra: bounded retries on repeated server errors
    def test_server_error_bounded_retries(self) -> None:
        with mock.patch(
            "llm._http_post",
            return_value=fake_response(503, text="unavailable"),
        ) as post:
            with self.assertRaises(llm.LLMServerError):
                self._call(
                    env_overrides={"LLM_MAX_RETRIES": "2", "LLM_RETRY_BASE_DELAY": "0.001"}
                )
        self.assertEqual(post.call_count, 3)

    # Extra: missing configuration
    def test_missing_configuration(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(llm.LLMConfigurationError):
                llm.call_llm("system", "user")
        with mock.patch.dict(os.environ, {"LLM_API_KEY": "your-api-key-here"}):
            with mock.patch("llm._http_post") as post:
                with self.assertRaises(llm.LLMConfigurationError):
                    llm.call_llm("system", "user")
            post.assert_not_called()


class TestAgent(TempDBMixin, unittest.TestCase):
    """Agent intents, extraction and financial validation."""

    def _invoice_payload(
        self,
        *,
        vendor: str = "ABC Traders",
        gstin: str = "27AABCA1234F1Z5",
        taxable: Any = 10000,
        rate: Any = 18,
        tax: Any = 1800,
        total: Any = 11800,
    ) -> Dict[str, Any]:
        return {
            "intent": "invoice",
            "vendor_name": vendor,
            "gstin": gstin,
            "invoice_no": "ABC/2026/101",
            "invoice_date": "2026-12-01",
            "taxable_amount": taxable,
            "tax_rate": rate,
            "tax_amount": tax,
            "total": total,
            "correction_text": None,
        }

    def _run(self, responses: List[Any], message: str = "check invoice") -> Dict[str, Any]:
        with mock.patch("agent.call_llm", side_effect=responses):
            return agent.handle_chat(message)

    # 5. Invoice classification
    def test_invoice_classification(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload()), "Looks fine."]
        )
        self.assertEqual(result["intent"], "invoice")

    # 6. Invoice extraction
    def test_invoice_extraction(self) -> None:
        result = self._run([json.dumps(self._invoice_payload()), "ok"])
        extracted = result["extracted"]
        self.assertEqual(extracted["vendor_name"], "ABC Traders")
        self.assertEqual(extracted["gstin"], "27AABCA1234F1Z5")
        self.assertEqual(extracted["invoice_no"], "ABC/2026/101")
        self.assertEqual(extracted["invoice_date"], "2026-12-01")
        self.assertEqual(extracted["taxable_amount"], 10000)
        self.assertEqual(extracted["tax_rate"], 18)
        self.assertEqual(extracted["tax_amount"], 1800)
        self.assertEqual(extracted["total"], 11800)

    # 7. Correct GST calculation produces no flags
    def test_correct_gst_and_total(self) -> None:
        result = self._run([json.dumps(self._invoice_payload()), "ok"])
        self.assertEqual(result["flags"], [])

    # 8. Incorrect GST calculation is flagged by Python
    def test_incorrect_gst(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload(tax=1700, total=11700)), "ok"]
        )
        self.assertTrue(any("Tax amount mismatch" in f for f in result["flags"]))
        self.assertFalse(any("Total mismatch" in f for f in result["flags"]))

    # 9. GSTIN mismatch
    def test_gstin_mismatch(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload(gstin="27WRONG0000X1Z9")), "ok"]
        )
        self.assertTrue(any("GSTIN mismatch" in f for f in result["flags"]))

    # 10. Total mismatch
    def test_total_mismatch(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload(total=99999)), "ok"]
        )
        self.assertTrue(any("Total mismatch" in f for f in result["flags"]))

    # 11. Unknown vendor
    def test_unknown_vendor(self) -> None:
        payload = self._invoice_payload(vendor="Ghost Supplies", gstin="XXGHOST0000X1Z9")
        result = self._run([json.dumps(payload), "ok"])
        self.assertTrue(any("was not found" in f for f in result["flags"]))
        self.assertEqual(result["memory_used"], [])
        self.assertEqual(memory.recall_memory("Ghost Supplies"), [])

    # Extra: fractional tax rate is interpreted safely
    def test_fractional_tax_rate(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload(rate=0.18, tax=1800, total=11800)), "ok"]
        )
        self.assertEqual(result["flags"], [])

    # Extra: reply LLM failure still returns validated results
    def test_reply_llm_failure_uses_deterministic_reply(self) -> None:
        result = self._run(
            [json.dumps(self._invoice_payload(tax=1500, total=11500)), llm.LLMTimeoutError()]
        )
        self.assertEqual(result["intent"], "invoice")
        self.assertTrue(any("Tax amount mismatch" in f for f in result["flags"]))
        self.assertIn("has been approved or paid", result["reply"])

    # Extra: classification failure propagates for the API layer to map
    def test_classification_failure_propagates(self) -> None:
        with mock.patch("agent.call_llm", side_effect=llm.LLMAuthenticationError()):
            with self.assertRaises(llm.LLMAuthenticationError):
                agent.handle_chat("hello")

    # 12. Saving vendor corrections
    def test_saving_correction(self) -> None:
        payload = {
            "intent": "correction",
            "vendor_name": "ABC Traders",
            "gstin": None,
            "invoice_no": None,
            "taxable_amount": None,
            "tax_rate": None,
            "tax_amount": None,
            "total": None,
            "correction_text": "Always double-check freight charges.",
        }
        result = self._run([json.dumps(payload)])
        self.assertEqual(result["intent"], "correction")
        self.assertIn("Always double-check freight charges.", memory.recall_memory("ABC Traders"))
        self.assertIn("Saved for ABC Traders", result["reply"])

    # 13. Recalling vendor memories during invoice checks
    def test_recalling_memories(self) -> None:
        memory.save_memory("ABC Traders", "Verify freight charges before approving.")
        result = self._run([json.dumps(self._invoice_payload()), "ok"])
        self.assertIn("Verify freight charges before approving.", result["memory_used"])
        self.assertTrue(
            any("Previously noted for this vendor" in f for f in result["flags"])
        )

    # 14. Memory isolation between vendors
    def test_memory_isolation_between_vendors(self) -> None:
        memory.save_memory("ABC Traders", "abc-only note")
        memory.save_memory("Mehta Logistics Pvt Ltd", "mehta-only note")
        abc = memory.recall_memory("ABC Traders")
        mehta = memory.recall_memory("Mehta Logistics Pvt Ltd")
        self.assertIn("abc-only note", abc)
        self.assertNotIn("mehta-only note", abc)
        self.assertIn("mehta-only note", mehta)
        self.assertNotIn("abc-only note", mehta)

    # Extra: duplicate and empty memories
    def test_duplicate_and_empty_memory(self) -> None:
        self.assertTrue(memory.save_memory("ABC Traders", "same note"))
        self.assertFalse(memory.save_memory("ABC Traders", "  same note  "))
        self.assertEqual(memory.recall_memory("ABC Traders"), ["same note"])
        with self.assertRaises(ValueError):
            memory.save_memory("ABC Traders", "   ")
        with self.assertRaises(ValueError):
            memory.save_memory("Does Not Exist", "note")

    # 15. Other intent
    def test_other_intent(self) -> None:
        payload = {
            "intent": "other",
            "vendor_name": None,
            "gstin": None,
            "invoice_no": None,
            "taxable_amount": None,
            "tax_rate": None,
            "tax_amount": None,
            "total": None,
            "correction_text": None,
        }
        result = self._run([json.dumps(payload), "I can check invoices."], "what can you do?")
        self.assertEqual(result["intent"], "other")
        self.assertEqual(result["flags"], [])
        self.assertEqual(result["reply"], "I can check invoices.")


class TestDatabaseAndAPI(TempDBMixin, unittest.TestCase):
    """Seed data, memory reset and HTTP error mapping."""

    def test_seed_data_and_abc_traders_has_no_memories(self) -> None:
        names = [v["name"] for v in db.get_vendors()]
        self.assertIn("ABC Traders", names)
        self.assertEqual(memory.recall_memory("ABC Traders"), [])
        self.assertGreater(len(db.get_bills()), 0)

    def test_reset_memories_and_unknown_vendor(self) -> None:
        memory.save_memory("ABC Traders", "temporary note")
        self.assertEqual(db.clear_memories("ABC Traders"), 1)
        self.assertEqual(memory.recall_memory("ABC Traders"), [])
        with self.assertRaises(ValueError):
            db.clear_memories("No Such Vendor")

    def test_api_error_mapping(self) -> None:
        from fastapi.testclient import TestClient

        cases = [
            (llm.LLMTimeoutError(), 504),
            (llm.LLMAuthenticationError(), 502),
            (llm.LLMResponseError(), 502),
            (sqlite3.OperationalError("locked"), 503),
            (RuntimeError("boom"), 500),
        ]
        for exc, expected_status in cases:
            with self.subTest(exc=type(exc).__name__):
                with mock.patch("main.agent.handle_chat", side_effect=exc):
                    with TestClient(main.app, raise_server_exceptions=False) as client:
                        response = client.post("/agent/chat", json={"message": "hi"})
                self.assertEqual(response.status_code, expected_status)
                self.assertNotIn("Traceback", response.text)


class TestFrontendWaitingState(unittest.TestCase):
    """Static check: waiting state is keyed by conversation, not global."""

    def test_pending_state_is_per_conversation(self) -> None:
        root = Path(__file__).resolve().parent
        state_src = (root / "frontend/js/state.js").read_text(encoding="utf-8")
        assistant_src = (root / "frontend/js/pages/assistant.js").read_text(encoding="utf-8")
        self.assertIn("pending:", state_src)
        self.assertIn("state.pending[state.activeConversationId || 'new']", assistant_src)
        self.assertNotIn("Checking with Pandas", assistant_src)
        self.assertIn("Thinking</", assistant_src.replace(" ", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
