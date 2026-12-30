"""Tests for the business & accounting copilot capabilities.

All LLM calls are mocked. Databases and uploaded files are temporary.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import db
import main
from backend.database.schema import init_dashboard_schema
from backend.services.cache import cache
from backend.storage import files as storage

LEDGER_CSV = (
    "vendor,category,amount_INR,date\n"
    "Alpha,Food,100,2026-11-01\n"
    "Beta,Food,200,2026-11-15\n"
    "Alpha,Travel,150,2026-12-01\n"
    "Beta,Travel,250,2026-12-05\n"
    "Gamma,Food,50,2026-12-10\n"
).encode()

MISSING_CSV = b"vendor,amount\nAlpha,10\nBeta,\nGamma,20\n"


class CopilotTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_hindsight_key = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db, self._old_storage = db.DB_PATH, storage.STORAGE_DIR
        db.DB_PATH = Path(self._tmp.name) / "copilot.db"
        storage.STORAGE_DIR = Path(self._tmp.name) / "uploads"
        db.init_db()
        init_dashboard_schema()
        cache.clear()
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        cache.clear()
        db.DB_PATH = self._old_db
        storage.STORAGE_DIR = self._old_storage
        if self._old_hindsight_key is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hindsight_key
        self._tmp.cleanup()

    def upload(self, content: bytes = LEDGER_CSV, name: str = "Ledger"):
        response = self.client.post(
            "/datasets/upload",
            files={"file": ("ledger.csv", content, "text/csv")},
            data={"name": name},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def no_gemini(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("Gemini was called unexpectedly")
        return (
            mock.patch("backend.services.planner.call_llm", side_effect=forbidden),
            mock.patch("backend.services.response.call_llm", side_effect=forbidden),
        )

    def ask(self, dataset_id, question, conversation_id=None):
        return self.client.post(
            "/agent/chat",
            json={
                "message": question,
                "dataset_id": dataset_id,
                "conversation_id": conversation_id,
            },
        )


class TestConversationalIntelligence(CopilotTestCase):
    def test_ranking_then_second_vendor_follow_up(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            first = self.ask(
                dataset_id,
                "Which vendor accounts for most of the amount_INR?",
            ).json()
            self.assertTrue(first["supported"], first["reply"])
            conversation_id = first["conversation_id"]
            second = self.ask(
                dataset_id,
                "How much did the second vendor receive?",
                conversation_id,
            ).json()
        self.assertTrue(second["supported"], second["reply"])
        self.assertAlmostEqual(
            second["supporting"]["results"]["value"], 250.0
        )
        self.assertTrue(any("vendor" in f["column"] for f in second["supporting"]["filters"]))
        self.assertTrue(second["context_used"])
        self.assertFalse(second["needs_clarification"])

    def test_show_this_vendor_transactions(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            first = self.ask(
                dataset_id, "Which vendor has the highest amount_INR?"
            ).json()
            follow = self.ask(
                dataset_id, "Show this vendor's transactions", first["conversation_id"]
            ).json()
        self.assertTrue(follow["supported"], follow["reply"])
        self.assertEqual(len(follow["supporting"]["filters"]), 1)
        self.assertEqual(follow["supporting"]["filters"][0]["value"], "Beta")

    def test_ambiguous_reference_requests_clarification(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(dataset_id, "Compare them with the first vendor.").json()
        self.assertFalse(response["supported"])
        self.assertTrue(response["needs_clarification"])
        self.assertIn("which vendor", response["reply"].lower())
        self.assertEqual(response["source"], "clarification")


class TestAnalyticalIntelligence(CopilotTestCase):
    def test_monthly_trend_is_calculated_locally(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(dataset_id, "How has amount_INR changed by month?").json()
        self.assertTrue(response["supported"], response["reply"])
        result = response["supporting"]["results"]
        self.assertIn(result["operation"], ("trend", "period"))
        self.assertEqual(len(result["rows"]), 2)
        self.assertTrue(response["follow_ups"])

    def test_period_comparison(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(
                dataset_id, "How much did we spend this month compared with last month?"
            ).json()
        self.assertTrue(response["supported"], response["reply"])
        result = response["supporting"]["results"]
        self.assertEqual(result["operation"], "period_compare")
        self.assertEqual(result["current"], 450.0)
        self.assertEqual(result["previous"], 300.0)
        self.assertAlmostEqual(result["change_pct"], 50.0)
        self.assertIn("Direct Answer", response["reply"])

    def test_concentration_and_professional_explanation(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(
                dataset_id, "Which vendor accounts for most of the amount_INR?"
            ).json()
        reply = response["reply"]
        self.assertIn("Direct Answer", reply)
        self.assertIn("Business Explanation", reply)
        self.assertIn("₹", reply)
        self.assertTrue(response["follow_ups"])

    def test_complex_question_uses_gemini_with_insights_plan(self) -> None:
        dataset_id = self.upload()
        calls = []

        def fake_llm(system_prompt, user_prompt, operation="llm_call"):
            calls.append(operation)
            if operation == "analysis_plan":
                return json.dumps({"operation": "insights", "filters": []})
            return "**Direct Answer:** Review the concentration figures for unusual patterns."

        with mock.patch("backend.services.planner.call_llm", side_effect=fake_llm), \
                mock.patch("backend.services.response.call_llm", side_effect=fake_llm):
            response = self.ask(dataset_id, "Summarize unusual patterns in this dataset.").json()
        # Tabular/concentration insights use the verified deterministic template
        # without a second LLM call, preserving exact Pandas numbers.
        self.assertEqual(calls, ["analysis_plan"])
        self.assertEqual(response["supporting"]["results"]["operation"], "insights")
        self.assertIn("Direct Answer", response["reply"])
        self.assertIn("Key Findings", response["reply"])
        self.assertTrue(response["supported"])

    def test_missing_values_not_treated_as_zero(self) -> None:
        dataset_id = self.upload(MISSING_CSV)
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(dataset_id, "What is the total amount?").json()
        self.assertTrue(response["supported"], response["reply"])
        self.assertAlmostEqual(response["supporting"]["results"]["value"], 30.0)
        self.assertIn("excluded", response["reply"].lower())
        self.assertEqual(response["supporting"]["results"]["excluded_missing"], 1)

    def test_missing_column_is_reported(self) -> None:
        dataset_id = self.upload()
        plan = {"operation": "sum", "value_column": "revenue", "filters": []}
        with mock.patch("backend.services.planner.call_llm", return_value=json.dumps(plan)), \
                mock.patch("backend.services.response.call_llm") as reply_llm:
            response = self.ask(dataset_id, "What is the total revenue?").json()
        self.assertFalse(response["supported"])
        self.assertIn("not a column", response["reply"])
        reply_llm.assert_not_called()

    def test_no_financial_actions_claimed(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(dataset_id, "Which category has the highest amount_INR?").json()
        self.assertNotIn("approved", response["reply"].lower())
        self.assertNotIn("paid the invoice", response["reply"].lower())

    def test_fast_answers_remain_fast(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            started = time.perf_counter()
            response = self.ask(dataset_id, "How many records are there?")
            elapsed = (time.perf_counter() - started) * 1000
        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 500)
        self.assertEqual(response.json()["source"], "deterministic")

    def test_dataset_isolation(self) -> None:
        first = self.upload()
        second = self.upload(b"vendor,amount_INR\nSolo,999\n", "Other")
        patches = self.no_gemini()
        with patches[0], patches[1]:
            a = self.ask(first, "What is the total amount_INR?").json()
            b = self.ask(second, "What is the total amount_INR?").json()
        self.assertAlmostEqual(a["supporting"]["results"]["value"], 750.0)
        self.assertAlmostEqual(b["supporting"]["results"]["value"], 999.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
