"""Performance and routing tests for the tiered question-answering pipeline.

Gemini is mocked everywhere. These tests prove SIMPLE/MODERATE questions never
reach it, COMPLEX questions still do, and caches are reused and invalidated.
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

PERF_CSV = (
    "vendor,category,amount,notes\n"
    + "\n".join(
        f"Vendor{i % 3},Cat{i % 4},{i * 10}.5,{'ok' if i % 9 else ''}"
        for i in range(2000)
    )
    + "\n"
).encode()

SMALL_CSV = b"vendor,amount\nAlpha,10\nBeta,20\nBeta,30\n"


class PerformanceTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_hindsight_key = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db, self._old_storage = db.DB_PATH, storage.STORAGE_DIR
        db.DB_PATH = Path(self._tmp.name) / "perf.db"
        storage.STORAGE_DIR = Path(self._tmp.name) / "uploads"
        db.init_db()
        init_dashboard_schema()
        cache.clear()
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        cache.clear()
        db.DB_PATH, storage.STORAGE_DIR = self._old_db, self._old_storage
        if self._old_hindsight_key is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hindsight_key
        self._tmp.cleanup()

    def upload(self, content: bytes = PERF_CSV, name: str = "Perf"):
        response = self.client.post(
            "/datasets/upload",
            files={"file": ("perf.csv", content, "text/csv")},
            data={"name": name},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    def no_gemini(self):
        """Any Gemini call becomes a loud failure."""
        def forbidden(*args, **kwargs):
            raise AssertionError("Gemini was called on a deterministic question")
        return (
            mock.patch("backend.services.planner.call_llm", side_effect=forbidden),
            mock.patch("backend.services.response.call_llm", side_effect=forbidden),
        )

    def ask(self, dataset_id: int, question: str):
        return self.client.post(
            "/agent/chat", json={"message": question, "dataset_id": dataset_id}
        )


class TestDeterministicFastPaths(PerformanceTestCase):
    def _assert_no_gemini_answer(self, dataset_id: int, question: str, expected: str):
        patches = self.no_gemini()
        with patches[0], patches[1]:
            response = self.ask(dataset_id, question)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["supported"], data["reply"])
        self.assertEqual(data["source"], "deterministic")
        self.assertIn(expected, data["reply"])
        return data

    def test_record_count_never_calls_gemini(self) -> None:
        self._assert_no_gemini_answer(
            self.upload(), "How many records are in this dataset?", "2,000 records"
        )

    def test_column_count_never_calls_gemini(self) -> None:
        self._assert_no_gemini_answer(
            self.upload(), "How many columns are present?", "4 columns"
        )

    def test_column_names_never_calls_gemini(self) -> None:
        data = self._assert_no_gemini_answer(
            self.upload(), "What are the column names?", "vendor, category, amount, notes"
        )
        self.assertEqual(data["supporting"]["results"]["column_count"], 4)

    def test_missing_values_never_calls_gemini(self) -> None:
        self._assert_no_gemini_answer(
            self.upload(), "How many missing values are there?", "missing values"
        )

    def test_duplicates_never_calls_gemini(self) -> None:
        data = self._assert_no_gemini_answer(
            self.upload(SMALL_CSV), "How many duplicate rows exist?", "duplicate row"
        )
        # Beta/20 and Beta/30 are distinct; no duplicates in SMALL_CSV.
        self.assertEqual(data["supporting"]["results"]["duplicate_rows"], 0)

    def test_basic_aggregations_never_call_gemini(self) -> None:
        dataset_id = self.upload(SMALL_CSV)
        cases = [
            ("What is the total amount?", 60.0),
            ("What is the average amount?", 20.0),
            ("What is the minimum amount?", 10.0),
            ("What is the maximum amount?", 30.0),
        ]
        patches = self.no_gemini()
        with patches[0], patches[1]:
            for question, expected in cases:
                with self.subTest(question=question):
                    data = self.ask(dataset_id, question).json()
                    self.assertEqual(data["source"], "deterministic", data["reply"])
                    self.assertAlmostEqual(data["supporting"]["results"]["value"], expected)

    def test_min_and_max_in_one_question(self) -> None:
        dataset_id = self.upload(SMALL_CSV)
        patches = self.no_gemini()
        with patches[0], patches[1]:
            data = self.ask(dataset_id, "What is the minimum and maximum amount?").json()
        self.assertEqual(data["source"], "deterministic")
        result = data["supporting"]["results"]
        self.assertEqual(result["min"], 10.0)
        self.assertEqual(result["max"], 30.0)

    def test_unique_field_never_calls_gemini(self) -> None:
        dataset_id = self.upload(SMALL_CSV)
        patches = self.no_gemini()
        with patches[0], patches[1]:
            data = self.ask(dataset_id, "How many unique vendors exist?").json()
        self.assertEqual(data["source"], "deterministic")
        self.assertEqual(data["supporting"]["results"]["distinct_count"], 2)

    def test_metadata_only_answer_does_not_load_csv(self) -> None:
        dataset_id = self.upload()
        with mock.patch("backend.services.cache.datasets_service.load_dataframe") as loader:
            self.ask(dataset_id, "How many records are in this dataset?")
        loader.assert_not_called()

    def test_latency_targets(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1]:
            cases = [
                ("How many records are in this dataset?", 300.0),
                ("How many columns are present?", 300.0),
                ("How many missing values are there?", 500.0),
                ("What is the total amount?", 750.0),
            ]
            for question, budget_ms in cases:
                started = time.perf_counter()
                response = self.ask(dataset_id, question)
                elapsed_ms = (time.perf_counter() - started) * 1000
                self.assertEqual(response.status_code, 200, response.text)
                self.assertLess(elapsed_ms, budget_ms, f"{question}: {elapsed_ms:.0f} ms")


class TestRoutingCachingAndIsolation(PerformanceTestCase):
    def test_complex_question_still_uses_gemini(self) -> None:
        dataset_id = self.upload(SMALL_CSV)
        plan = {
            "operation": "group_by",
            "group_column": "vendor",
            "value_column": "amount",
            "limit": 5,
        }
        llm_calls = []

        def fake_llm(system_prompt, user_prompt, operation="llm_call"):
            llm_calls.append(operation)
            if operation == "analysis_plan":
                return json.dumps(plan)
            return "Vendor Alpha contributes the largest verified total."

        with mock.patch("backend.services.planner.call_llm", side_effect=fake_llm), \
                mock.patch("backend.services.response.call_llm", side_effect=fake_llm):
            data = self.ask(dataset_id, "Summarize unusual patterns in this dataset.").json()
        # Tabular group_by results use the deterministic template without a second LLM call.
        self.assertEqual(llm_calls, ["analysis_plan"])
        self.assertTrue(data["supported"])
        self.assertEqual(data["supporting"]["results"]["operation"], "group_by")

    def test_cached_dataframe_is_reused(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        with patches[0], patches[1], \
                mock.patch("backend.services.cache.datasets_service.load_dataframe", wraps=__import__(
                    "backend.services.datasets", fromlist=["load_dataframe"]
                ).load_dataframe) as loader:
            self.ask(dataset_id, "What is the total amount?")
            self.ask(dataset_id, "What is the average amount?")
        self.assertEqual(loader.call_count, 1)

    def test_cache_invalidation(self) -> None:
        dataset_id = self.upload()
        patches = self.no_gemini()
        # Metadata cache returns the stored value until invalidated.
        with mock.patch("backend.database.datasets.get_dataset", wraps=__import__(
            "backend.database.datasets", fromlist=["get_dataset"]
        ).get_dataset) as reader:
            cache.metadata(dataset_id)
            cache.metadata(dataset_id)
        first_reads = reader.call_count

        cache.invalidate(dataset_id)
        self.assertEqual(cache.stats()["frame_entries"], 0)
        with patches[0], patches[1]:
            self.ask(dataset_id, "What is the total amount?")
        self.assertEqual(cache.stats()["frame_entries"], 1)
        cache.invalidate(dataset_id)
        self.assertEqual(cache.stats()["frame_entries"], 0)

        with mock.patch("backend.database.datasets.get_dataset", wraps=__import__(
            "backend.database.datasets", fromlist=["get_dataset"]
        ).get_dataset) as reader2:
            cache.metadata(dataset_id)
        self.assertEqual(reader2.call_count, 1)
        self.assertGreaterEqual(first_reads, 1)

    def test_dataset_isolation(self) -> None:
        first = self.upload(SMALL_CSV, "First")
        second = self.upload(b"vendor,amount\nOnly,100\n", "Second")
        patches = self.no_gemini()
        with patches[0], patches[1]:
            total_a = self.ask(first, "What is the total amount?").json()
            total_b = self.ask(second, "What is the total amount?").json()
            count_b = self.ask(second, "How many records are in this dataset?").json()
        self.assertEqual(total_a["supporting"]["results"]["value"], 60.0)
        self.assertEqual(total_b["supporting"]["results"]["value"], 100.0)
        self.assertIn("1 record", count_b["reply"])
        self.assertEqual(total_a["dataset_id"], first)
        self.assertEqual(total_b["dataset_id"], second)

    def test_perf_log_has_no_question_text(self) -> None:
        dataset_id = self.upload(SMALL_CSV)
        patches = self.no_gemini()
        with patches[0], patches[1], self.assertLogs("backend.services.perf", level="INFO") as logs:
            self.ask(dataset_id, "How many records are in this dataset?")
        line = "\n".join(logs.output)
        self.assertIn("tier=simple", line)
        self.assertIn("total_ms=", line)
        self.assertNotIn("How many records", line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
