"""Offline dashboard tests: CSV, Pandas analysis, isolation and LLM failures.

No live Gemini calls. All database files and uploaded CSVs are temporary, and
the production vouch_agent.db is never touched.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import db
import llm
import main
from backend.database.schema import init_dashboard_schema
from backend.storage import files as storage

CSV_DATA = b"""name,category,amount,notes
Alpha,Food,100,ok
Beta,Food,200,
Gamma,Travel,300,ok
Alpha,Food,100,ok
Delta,Travel,,late
"""

OTHER_CSV = b"""product,price
Widget,10
Gadget,20
"""


class DashboardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._old_hindsight_key = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_storage = storage.STORAGE_DIR
        db.DB_PATH = Path(self._tmp.name) / "test.db"
        storage.STORAGE_DIR = Path(self._tmp.name) / "uploads"
        db.init_db()
        init_dashboard_schema()
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        db.DB_PATH = self._old_db
        storage.STORAGE_DIR = self._old_storage
        if self._old_hindsight_key is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hindsight_key
        self._tmp.cleanup()

    def upload(self, data: bytes = CSV_DATA, filename: str = "sales.csv", name: str = "Sales"):
        return self.client.post(
            "/datasets/upload",
            files={"file": (filename, data, "text/csv")},
            data={"name": name},
        )

    def offline_llm(self, stack: ExitStack) -> None:
        """Force deterministic planners/replies without any network call."""
        stack.enter_context(
            mock.patch("backend.services.planner.call_llm", side_effect=llm.LLMTimeoutError())
        )
        stack.enter_context(
            mock.patch("backend.services.response.call_llm", side_effect=llm.LLMTimeoutError())
        )

    def ask(self, dataset_id: int, question: str, conversation_id=None):
        return self.client.post(
            "/agent/chat",
            json={
                "message": question,
                "dataset_id": dataset_id,
                "conversation_id": conversation_id,
            },
        )


class TestDatasetManagement(DashboardTestCase):
    def test_upload_valid_csv(self) -> None:
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.text)
        data = response.json()
        self.assertEqual(data["name"], "Sales")
        self.assertEqual(data["row_count"], 5)
        self.assertEqual(data["column_count"], 4)
        self.assertEqual(data["status"], "ready")
        self.assertTrue(Path(data["storage_path"]).is_file())

    def test_invalid_csv_files(self) -> None:
        cases = [
            (b"a,b\n1,2", "data.txt"),
            (b"", "empty.csv"),
            (b'a,b\n"unterminated,2\n', "broken.csv"),
        ]
        for data, filename in cases:
            with self.subTest(filename=filename):
                response = self.upload(data, filename)
                self.assertEqual(response.status_code, 400, response.text)
        with mock.patch("backend.services.datasets._max_upload_bytes", return_value=10):
            response = self.upload(CSV_DATA)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.client.get("/datasets").json()), 0)

    def test_preview(self) -> None:
        dataset_id = self.upload().json()["id"]
        response = self.client.get(f"/datasets/{dataset_id}/preview")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["columns"], ["name", "category", "amount", "notes"])
        self.assertEqual(data["returned"], 5)
        self.assertEqual(data["total_rows"], 5)
        self.assertFalse(data["truncated"])
        self.assertEqual(
            self.client.get(f"/datasets/{dataset_id}/preview?limit=2").json()["returned"], 2
        )

    def test_profile_missing_and_duplicates(self) -> None:
        dataset_id = self.upload().json()["id"]
        response = self.client.get(f"/datasets/{dataset_id}/profile")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["row_count"], 5)
        self.assertEqual(data["total_missing"], 2)
        self.assertEqual(data["duplicate_rows"], 1)
        self.assertEqual(data["dtypes"]["amount"], "numeric")
        self.assertEqual(data["dtypes"]["category"], "text")
        self.assertEqual(data["missing_values"]["amount"], 1)
        self.assertEqual(data["missing_values"]["notes"], 1)
        self.assertGreater(data["completeness"], 80)
        self.assertTrue(any("records" in q for q in data["suggested_questions"]))

    def test_stats_from_backend(self) -> None:
        self.upload()
        stats = self.client.get("/stats").json()
        self.assertEqual(stats["total_datasets"], 1)
        self.assertEqual(stats["total_records"], 5)
        self.assertEqual(stats["total_columns"], 4)
        self.assertEqual(stats["missing_values"], 2)
        self.assertEqual(stats["duplicate_rows"], 1)

    def test_delete_dataset(self) -> None:
        response = self.upload()
        dataset = response.json()
        path = Path(dataset["storage_path"])
        deleted = self.client.delete(f"/datasets/{dataset['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(path.exists())
        self.assertEqual(self.client.get(f"/datasets/{dataset['id']}").status_code, 404)

    def test_settings_does_not_expose_key(self) -> None:
        data = self.client.get("/settings").json()
        self.assertIn("api_key_configured", data)
        self.assertNotIn("api_key", data)
        self.assertNotIn("your-api-key-here", json.dumps(data))


class TestAnalysisEngine(DashboardTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.dataset_id = self.upload().json()["id"]

    def ask_offline(self, question: str, conversation_id=None):
        with ExitStack() as stack:
            self.offline_llm(stack)
            return self.ask(self.dataset_id, question, conversation_id)

    def test_count(self) -> None:
        response = self.ask_offline("How many records are present?")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["supported"])
        self.assertEqual(data["supporting"]["record_count"], 5)

    def test_numeric_aggregations(self) -> None:
        expectations = {
            "Calculate the total amount.": 700.0,
            "What is the average amount?": 175.0,
            "Find the minimum amount.": 100.0,
            "Find the maximum amount.": 300.0,
        }
        for question, expected in expectations.items():
            with self.subTest(question=question):
                data = self.ask_offline(question).json()
                self.assertTrue(data["supported"], data.get("reply"))
                self.assertAlmostEqual(data["supporting"]["results"]["value"], expected)

    def test_missing_values_question(self) -> None:
        data = self.ask_offline("Identify missing values.").json()
        result = data["supporting"]["results"]
        self.assertEqual(result["operation"], "missing")
        row = next(row for row in result["rows"] if row["column"] == "amount")
        self.assertEqual(row["missing"], 1)

    def test_duplicate_detection_question(self) -> None:
        data = self.ask_offline("Find duplicate records.").json()
        self.assertEqual(data["supporting"]["results"]["duplicate_rows"], 1)

    def test_filtering(self) -> None:
        data = self.ask_offline("Show rows where amount > 200").json()
        self.assertTrue(data["supported"], data.get("reply"))
        result = data["supporting"]["results"]
        self.assertEqual(result["record_count"], 1)
        self.assertTrue(any(f["operator"] == ">" for f in data["supporting"]["filters"]))

    def test_sorting(self) -> None:
        data = self.ask_offline("Show the top 3 rows by amount").json()
        self.assertTrue(data["supported"])
        result = data["supporting"]["results"]
        self.assertEqual(result["operation"], "sort")
        self.assertEqual(result["rows"][0]["amount"], 300)
        self.assertEqual(len(result["rows"]), 3)

    def test_grouping(self) -> None:
        data = self.ask_offline("Which category has the highest total amount?").json()
        self.assertTrue(data["supported"], data.get("reply"))
        result = data["supporting"]["results"]
        self.assertEqual(result["operation"], "group_by")
        self.assertEqual(result["group_column"], "category")

    def test_unsupported_question(self) -> None:
        response = self.ask_offline("What is the capital of France?")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["supported"])
        self.assertIn("can't answer", data["reply"].lower())

    def test_unknown_column_from_gemini_plan(self) -> None:
        plan = {
            "operation": "sum",
            "value_column": "revenue",
            "filters": [],
            "limit": 10,
        }
        with ExitStack() as stack:
            stack.enter_context(
                mock.patch("backend.services.planner.call_llm", return_value=json.dumps(plan))
            )
            stack.enter_context(
                mock.patch("backend.services.response.call_llm", side_effect=llm.LLMTimeoutError())
            )
            data = self.ask(self.dataset_id, "What is the total revenue?").json()
        self.assertFalse(data["supported"])
        self.assertIn("not a column", data["reply"])

    def test_llm_timeout_handling(self) -> None:
        data = self.ask_offline("Calculate the total amount.").json()
        self.assertTrue(data["supported"])
        self.assertEqual(data["source"], "deterministic")
        self.assertIn("700.00", data["reply"])

    def test_reply_numeric_guard(self) -> None:
        invented = "The total amount is 999999.00 across all records."
        with ExitStack() as stack:
            self.offline_llm(stack)
            stack.enter_context(
                mock.patch("backend.services.response.call_llm", return_value=invented)
            )
            data = self.ask(self.dataset_id, "Calculate the total amount.").json()
        self.assertNotIn("999999", data["reply"])
        self.assertIn("700.00", data["reply"])

    def test_dataset_isolation(self) -> None:
        other_id = self.upload(OTHER_CSV, "products.csv", "Products").json()["id"]
        with ExitStack() as stack:
            self.offline_llm(stack)
            first = self.ask(self.dataset_id, "Calculate the total amount.").json()
            second = self.ask(other_id, "Calculate the total price.").json()
            self.assertAlmostEqual(first["supporting"]["results"]["value"], 700.0)
            self.assertAlmostEqual(second["supporting"]["results"]["value"], 30.0)
        first_dataset = self.client.get(f"/datasets/{self.dataset_id}").json()
        self.assertEqual(first_dataset["row_count"], 5)
        self.assertEqual(self.client.get(f"/datasets/{other_id}").json()["row_count"], 2)

    def test_conversation_persistence(self) -> None:
        first = self.ask_offline("How many records are present?").json()
        conversation_id = first["conversation_id"]
        self.ask_offline("Identify missing values.", conversation_id)
        conversations = self.client.get("/history").json()
        self.assertTrue(any(item["id"] == conversation_id for item in conversations))
        detail = self.client.get(f"/history/{conversation_id}").json()
        self.assertEqual(len(detail["messages"]), 4)
        self.assertEqual([m["role"] for m in detail["messages"]], ["user", "assistant", "user", "assistant"])

    def test_history_kept_after_dataset_deletion(self) -> None:
        conversation_id = self.ask_offline("How many records are present?").json()["conversation_id"]
        self.client.delete(f"/datasets/{self.dataset_id}")
        detail = self.client.get(f"/history/{conversation_id}").json()
        self.assertEqual(len(detail["messages"]), 2)
        self.assertEqual(detail["dataset_id"], None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
