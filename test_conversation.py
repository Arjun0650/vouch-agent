"""Broad, data-driven checks for general conversation routing.

One dataset is selected in every case. No live LLM or Hindsight calls are made.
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
import hindsight_memory
import main
from backend.database.schema import init_dashboard_schema
from backend.services import intent as intent_service
from backend.services.cache import cache
from backend.storage import files as storage

CSV = (
    b"vendor,category,amount,date\n"
    b"Alpha,Food,100,2026-11-01\n"
    b"Beta,Travel,200,2026-11-15\n"
    b"Alpha,Food,150,2026-12-01\n"
    b"Gamma,Travel,250,2026-12-05\n"
)

FALLBACK = "i can't answer that with the supported analysis operations"


class ConversationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_key = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db, self._old_storage = db.DB_PATH, storage.STORAGE_DIR
        db.DB_PATH = Path(self._tmp.name) / "c.db"
        storage.STORAGE_DIR = Path(self._tmp.name) / "uploads"
        db.init_db()
        init_dashboard_schema()
        cache.clear()
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.client.__enter__()
        response = self.client.post(
            "/datasets/upload",
            files={"file": ("ledger.csv", CSV, "text/csv")},
            data={"name": "Ledger"},
        )
        self.dataset_id = response.json()["id"]

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        cache.clear()
        db.DB_PATH = self._old_db
        storage.STORAGE_DIR = self._old_storage
        if self._old_key is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_key
        self._tmp.cleanup()

    def ask(self, text: str):
        return self.client.post(
            "/agent/chat",
            json={"message": text, "dataset_id": self.dataset_id},
        )

    def assert_no_gemini(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("Unexpected LLM call")
        return (
            mock.patch("backend.services.planner.call_llm", side_effect=forbidden),
            mock.patch("backend.services.response.call_llm", side_effect=forbidden),
            mock.patch("backend.services.intent.call_llm", side_effect=forbidden),
            mock.patch("backend.services.chitchat.call_fast_llm", side_effect=forbidden),
        )


CASES = [
    ("greeting short", "hi", "chitchat", False),
    ("greeting hello", "Hello there!", "chitchat", False),
    ("greeting informal", "Yo!", "chitchat", False),
    ("thanks", "Many thanks for that", "chitchat", False),
    ("small talk", "How is your day going?", "chitchat", False),
    ("small talk fine", "I'm doing fine, thanks", "chitchat", False),
    ("capability", "What can you do?", "chitchat", False),
    ("help", "help", "chitchat", False),
    ("identity", "Who are you?", "chitchat", False),
    ("dataset overview", "What is this dataset about?", "chitchat", False),
    ("file overview", "Tell me about this file", "chitchat", False),
    ("count", "How many records are present?", "data_question", True),
    ("sum", "What is the total amount?", "data_question", True),
    ("average", "What is the average amount?", "data_question", True),
    ("group", "Which category has the highest amount?", "data_question", True),
    ("filter", "Show rows where amount > 150", "data_question", True),
    ("sort", "Show the top 3 rows by amount", "data_question", True),
    ("missing", "Identify missing values.", "data_question", True),
    ("duplicates", "Find duplicate records.", "data_question", True),
    ("wrong field", "What is the total revenue?", "data_question", False),
    ("memory statement", "Remember: always use invoice numbers", "memory_statement", False),
    ("memory question", "What do you remember?", "memory_query", False),
]


class TestBroadConversation(ConversationTestCase):
    def test_all_cases(self) -> None:
        for label, text, expected_intent, is_data in CASES:
            with self.subTest(case=label):
                patches = self.assert_no_gemini()
                with patches[0], patches[1], patches[2], patches[3], \
                        mock.patch("hindsight_memory.recall", return_value=[]) as recalled:
                    if label == "wrong field":
                        # A real data question whose column does not exist.
                        plan = {"operation": "sum", "value_column": "revenue", "filters": []}
                        with mock.patch("backend.services.planner.call_llm",
                                        side_effect=lambda *a, **k: json.dumps(plan)):
                            response = self.ask(text)
                    else:
                        response = self.ask(text)
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertEqual(data["intent"], expected_intent, (label, data["reply"]))
                self.assertNotIn(FALLBACK, data["reply"].lower())
                if not is_data and expected_intent == "chitchat":
                    recalled.assert_not_called()
                    self.assertEqual(data["memories_used"], [])

    def test_help_lists_real_operations(self) -> None:
        patches = self.assert_no_gemini()
        with patches[0], patches[1], patches[2], patches[3], mock.patch("hindsight_memory.recall", return_value=[]):
            data = self.ask("What can you do?").json()
        self.assertIn("totals", data["reply"])
        self.assertIn("filtering", data["reply"])
        self.assertIn("Ledger", data["reply"])

    def test_verified_numbers(self) -> None:
        patches = self.assert_no_gemini()
        with patches[0], patches[1], patches[2], patches[3], mock.patch("hindsight_memory.recall", return_value=[]):
            cases = {
                "How many records are present?": None,
                "What is the total amount?": 700.0,
                "What is the average amount?": 175.0,
            }
            for question, expected in cases.items():
                with self.subTest(question=question):
                    data = self.ask(question).json()
                    self.assertEqual(data["intent"], "data_question")
                    if expected is not None:
                        self.assertAlmostEqual(data["supporting"]["results"]["value"], expected)

    def test_unsupported_data_question_has_no_invented_value(self) -> None:
        plan = {"operation": "sum", "value_column": "revenue", "filters": []}
        with mock.patch("backend.services.intent.call_llm",
                        side_effect=AssertionError("classifier should be local")), \
                mock.patch("backend.services.planner.call_llm",
                           side_effect=lambda *a, **k: json.dumps(plan)), \
                mock.patch("hindsight_memory.recall", return_value=[]):
            data = self.ask("What is the total revenue?").json()
        self.assertFalse(data["supported"])
        self.assertIn("not a column", data["reply"])

    def test_timing_log_has_intent_and_cache_hits(self) -> None:
        patches = self.assert_no_gemini()
        with patches[0], patches[1], patches[2], patches[3], \
                mock.patch("hindsight_memory.recall", return_value=[]), \
                self.assertLogs("backend.services.perf", level="INFO") as logs:
            self.ask("hi")
        self.assertTrue(any("chat.perf" in line and "intent=chitchat" in line for line in logs.output))

        with patches[0], patches[1], patches[2], patches[3], \
                mock.patch("hindsight_memory.recall", return_value=[]), \
                self.assertLogs("backend.services.perf", level="INFO") as data_logs:
            self.ask("What is the total amount?")
            self.ask("What is the total amount?")
        self.assertTrue(any("cache_hits=" in line for line in data_logs.output))
        self.assertGreaterEqual(cache.stats().get("frame_hits", 0), 1)

    def test_fast_paths(self) -> None:
        patches = self.assert_no_gemini()
        with patches[0], patches[1], patches[2], patches[3], mock.patch("hindsight_memory.recall", return_value=[]):
            started = time.perf_counter()
            self.ask("hi")
            chat_ms = (time.perf_counter() - started) * 1000
            started = time.perf_counter()
            self.ask("What is the total amount?")
            data_ms = (time.perf_counter() - started) * 1000
        self.assertLess(chat_ms, 300)
        self.assertLess(data_ms, 1000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
