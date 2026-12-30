"""Offline tests for the optional Hindsight memory layer.

No Hindsight server or API key is needed. The SDK client is mocked, and the
fake responses follow the documented ``response.results[].text`` shape.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi.testclient import TestClient

import db
import hindsight_memory
import main
from backend.database.schema import init_dashboard_schema
from backend.services.cache import cache
from backend.storage import files as storage

CSV = b"vendor,amount\nAlpha,10\nBeta,20\nGamma,30\n"


class FakeClient:
    def __init__(self, results=None, error=None):
        self.results = results or []
        self.error = error
        self.calls = []

    def __enter__(self):
        if self.error:
            raise self.error
        return self

    def __exit__(self, *args):
        return False

    def recall(self, **kwargs):
        self.calls.append(("recall", kwargs))
        return SimpleNamespace(results=self.results)

    def retain(self, **kwargs):
        self.calls.append(("retain", kwargs))
        return None


class TestHindsightLayer(unittest.TestCase):
    def test_disabled_without_api_key(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(hindsight_memory.recall("hello"), [])
            self.assertFalse(hindsight_memory.retain("a fact"))

    def test_recall_uses_documented_api(self) -> None:
        fake = FakeClient(results=[
            SimpleNamespace(text="Vendor Alpha prefers weekly summaries", type="world", id="r1"),
            SimpleNamespace(text="Total spend was 60.00", type="observation", id="r2"),
        ])
        with mock.patch.dict(os.environ, {"HINDSIGHT_API_KEY": "test-key"}, clear=True), \
                mock.patch.object(hindsight_memory, "_client", return_value=fake):
            items = hindsight_memory.recall("spending habits", limit=2)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["text"], "Vendor Alpha prefers weekly summaries")
        name, kwargs = fake.calls[0]
        self.assertEqual(name, "recall")
        self.assertEqual(kwargs["bank_id"], "vouch-ai-business")
        self.assertEqual(kwargs["query"], "spending habits")
        self.assertEqual(kwargs["budget"], "low")
        self.assertIn("Relevant memory from past sessions", hindsight_memory.memory_note(items))

    def test_retain_uses_documented_api(self) -> None:
        fake = FakeClient()
        with mock.patch.dict(os.environ, {"HINDSIGHT_API_KEY": "test-key"}, clear=True), \
                mock.patch.object(hindsight_memory, "_client", return_value=fake):
            ok = hindsight_memory.retain(
                "The dataset has columns vendor and amount",
                context="dataset-upload",
                metadata={"source": "upload"},
            )
        self.assertTrue(ok)
        name, kwargs = fake.calls[0]
        self.assertEqual(name, "retain")
        self.assertEqual(kwargs["bank_id"], "vouch-ai-business")
        self.assertIn("columns vendor and amount", kwargs["content"])
        self.assertEqual(kwargs["context"], "dataset-upload")

    def test_fail_soft_when_client_unavailable(self) -> None:
        with mock.patch.dict(os.environ, {"HINDSIGHT_API_KEY": "test-key"}, clear=True), \
                mock.patch.object(hindsight_memory, "_client", side_effect=RuntimeError("offline")):
            self.assertEqual(hindsight_memory.recall("hello"), [])
            self.assertFalse(hindsight_memory.retain("a fact"))

    def test_short_facts_never_include_raw_rows(self) -> None:
        facts = hindsight_memory.short_facts(
            "What is the total amount?",
            {"name": "Ledger", "columns_json": [
                {"name": "vendor", "dtype": "text"}, {"name": "amount", "dtype": "numeric"}
            ]},
            {"operation": "sum", "column": "amount", "value": 60.0,
             "record_count": 3, "rows": [{"vendor": "Alpha"}]},
        )
        joined = " ".join(facts)
        self.assertNotIn("Alpha", joined)
        self.assertIn("amount", joined)
        self.assertIn("60.00", joined)


class TestChatIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = {
            k: os.environ.get(k)
            for k in ("HINDSIGHT_API_KEY", "LLM_API_KEY", "LLM_BASE_URL")
        }
        os.environ["HINDSIGHT_API_KEY"] = ""
        os.environ["LLM_API_KEY"] = ""
        os.environ["LLM_BASE_URL"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db, self._old_storage = db.DB_PATH, storage.STORAGE_DIR
        db.DB_PATH = Path(self._tmp.name) / "h.db"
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
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _upload(self):
        response = self.client.post(
            "/datasets/upload",
            files={"file": ("ledger.csv", CSV, "text/csv")},
            data={"name": "Ledger"},
        )
        return response.json()["id"]

    def test_recalled_memory_in_prompt_and_response(self) -> None:
        dataset_id = self._upload()
        memory_item = {"text": "User prefers totals in rupees", "type": "world", "id": "m1"}
        prompts = []

        def fake_llm(system_prompt, user_prompt, operation="llm_call"):
            prompts.append(user_prompt)
            if operation == "analysis_plan":
                return json.dumps({"operation": "sum", "value_column": "amount", "filters": []})
            return "The total amount is 60.00."

        with mock.patch("hindsight_memory.recall", return_value=[memory_item]) as recalled, \
                mock.patch("hindsight_memory.retain", return_value=True) as retained, \
                mock.patch("backend.services.planner.call_llm", side_effect=fake_llm), \
                mock.patch("backend.services.response.call_llm", side_effect=fake_llm):
            response = self.client.post(
                "/agent/chat",
                json={"message": "Summarize the spending pattern.", "dataset_id": dataset_id},
            )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["memories_used"], [memory_item])
        self.assertAlmostEqual(data["supporting"]["results"]["value"], 60.0)
        self.assertTrue(any("Relevant memory from past sessions" in prompt for prompt in prompts))
        self.assertTrue(any("User prefers totals in rupees" in prompt for prompt in prompts))
        recalled.assert_called_once()
        retained.assert_called()
        events = data["memory_events"]
        self.assertIn("RECALL", [event["type"] for event in events])
        self.assertIn("RETAIN", [event["type"] for event in events])
        self.assertEqual(
            next(event for event in events if event["type"] == "RECALL")["count_or_text"], 1
        )

    def test_use_memory_false_skips_recall_and_retain(self) -> None:
        dataset_id = self._upload()

        def fake_llm(system_prompt, user_prompt, operation="llm_call"):
            if operation == "analysis_plan":
                return json.dumps({"operation": "sum", "value_column": "amount", "filters": []})
            return "The total amount is 60.00."

        with mock.patch("hindsight_memory.recall") as recalled, \
                mock.patch("hindsight_memory.retain") as retained, \
                mock.patch("backend.services.planner.call_llm", side_effect=fake_llm) as planner, \
                mock.patch("backend.services.response.call_llm", side_effect=fake_llm) as responder:
            response = self.client.post(
                "/agent/chat",
                json={
                    "message": "Summarize the spending pattern.",
                    "dataset_id": dataset_id,
                    "use_memory": False,
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        recalled.assert_not_called()
        retained.assert_not_called()
        self.assertEqual(data["memories_used"], [])
        self.assertEqual(data["memory_events"], [])
        self.assertAlmostEqual(data["supporting"]["results"]["value"], 60.0)
        prompt = planner.call_args.args[1]
        responder_prompt = responder.call_args.args[1]
        self.assertNotIn("Relevant memory from past sessions", prompt)
        self.assertNotIn("Relevant memory from past sessions", responder_prompt)

    def test_use_memory_missing_defaults_to_true(self) -> None:
        dataset_id = self._upload()
        with mock.patch("hindsight_memory.recall", return_value=[]) as recalled, \
                mock.patch("hindsight_memory.retain", return_value=True) as retained, \
                mock.patch("backend.services.planner.call_llm",
                           return_value=json.dumps({"operation": "count", "filters": []})), \
                mock.patch("backend.services.response.call_llm",
                           return_value="There are 3 records."):
            response = self.client.post(
                "/agent/chat",
                json={"message": "How many records are present?", "dataset_id": dataset_id},
            )
        self.assertEqual(response.status_code, 200, response.text)
        recalled.assert_called_once()
        retained.assert_called_once()

    def test_upload_retains_short_fact(self) -> None:
        with mock.patch("hindsight_memory.retain", return_value=True) as retained:
            self._upload()
        retained.assert_called_once()
        kwargs = retained.call_args.kwargs
        self.assertEqual(kwargs["context"], "dataset-upload")
        self.assertNotIn("Alpha", kwargs.get("content") or retained.call_args.args[0])


class TestConversationIntents(TestChatIntegration):
    def _ask(self, text, dataset_id, use_memory=None):
        payload = {"message": text, "dataset_id": dataset_id}
        if use_memory is not None:
            payload["use_memory"] = use_memory
        return self.client.post("/agent/chat", json=payload)

    def test_memory_statement_is_retained_with_scoped_prefix(self) -> None:
        dataset_id = self._upload()

        def forbidden(*args, **kwargs):
            raise AssertionError("Data planner was called for a memory statement")

        with mock.patch.object(hindsight_memory, "is_correction_or_preference", return_value=True), \
                mock.patch("hindsight_memory.recall", return_value=[]), \
                mock.patch("hindsight_memory.retain", return_value=True) as retained, \
                mock.patch("backend.services.planner.call_llm", side_effect=forbidden), \
                mock.patch("backend.services.response.call_llm", side_effect=forbidden):
            response = self._ask("Remember: always use invoice numbers as the key.", dataset_id)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["reply"].startswith("Noted. I've saved this and will apply it from now on."))
        content = retained.call_args.args[0]
        self.assertTrue(content.startswith("General preference:") or content.startswith("For dataset '"))
        self.assertIn("use invoice numbers as the key", content)
        self.assertIn("RETAIN", [event["type"] for event in data["memory_events"]])

    def test_memory_statement_with_memory_off_is_not_retained(self) -> None:
        dataset_id = self._upload()
        with mock.patch.object(hindsight_memory, "is_correction_or_preference", return_value=True), \
                mock.patch("hindsight_memory.recall") as recalled, \
                mock.patch("hindsight_memory.retain") as retained:
            response = self._ask("Remember: always use invoice numbers.", dataset_id, use_memory=False)
        recalled.assert_not_called()
        retained.assert_not_called()
        self.assertEqual(response.json()["memories_used"], [])

    def test_memory_query_lists_recalled_facts(self) -> None:
        dataset_id = self._upload()
        item = {"text": "User prefers weekly summaries", "type": "world", "id": "m1"}

        def forbidden(*args, **kwargs):
            raise AssertionError("Data planner was called for a memory query")

        with mock.patch("hindsight_memory.recall", return_value=[item]), \
                mock.patch("hindsight_memory.retain") as retained, \
                mock.patch("backend.services.planner.call_llm", side_effect=forbidden), \
                mock.patch("backend.services.response.call_llm", side_effect=forbidden):
            response = self._ask("What do you remember about my preferences?", dataset_id)
        data = response.json()
        self.assertIn("User prefers weekly summaries", data["reply"])
        self.assertEqual(data["memories_used"], [item])
        retained.assert_not_called()

    def test_chitchat_mentions_dataset_and_real_columns(self) -> None:
        dataset_id = self._upload()

        def forbidden(*args, **kwargs):
            raise AssertionError("Data planner was called for chitchat")

        with mock.patch("hindsight_memory.recall", return_value=[]), \
                mock.patch("backend.services.planner.call_llm", side_effect=forbidden), \
                mock.patch("backend.services.response.call_llm", side_effect=forbidden):
            response = self._ask("Hello, who are you and what can you do?", dataset_id)
        data = response.json()
        self.assertIn("Vouch AI", data["reply"])
        self.assertIn("Ledger", data["reply"])
        self.assertIn("vendor", data["reply"])
        self.assertEqual(data["source"], "conversational")

    def test_unsupported_action_explains_missing_capability(self) -> None:
        dataset_id = self._upload()

        def forbidden(*args, **kwargs):
            raise AssertionError("Data planner was called for an unsupported action")

        with mock.patch("hindsight_memory.recall", return_value=[]), \
                mock.patch("backend.services.planner.call_llm", side_effect=forbidden), \
                mock.patch("backend.services.response.call_llm", side_effect=forbidden):
            response = self._ask("Approve the invoice and pay it now.", dataset_id)
        data = response.json()
        self.assertFalse(data["supported"])
        self.assertIn("can't approve", data["reply"])
        self.assertIn("Which", data["reply"])

    def test_malformed_plan_retries_once_then_conversational_fallback(self) -> None:
        dataset_id = self._upload()

        def bad_plan(*args, **kwargs):
            return "this is not json"

        with mock.patch("hindsight_memory.recall", return_value=[]), \
                mock.patch("backend.services.planner.call_llm", side_effect=bad_plan) as planner, \
                mock.patch("backend.services.response.call_llm") as responder:
            response = self._ask("Summarize unusual patterns in this dataset.", dataset_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(planner.call_count, 2)
        responder.assert_not_called()
        data = response.json()
        self.assertEqual(data["source"], "conversational")
        self.assertNotIn("I can only answer questions grounded", data["reply"])


class TestMemoriesEndpoint(TestChatIntegration):
    def test_memories_empty_without_key(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            response = self.client.get("/memories")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_memories_from_hindsight_client(self) -> None:
        unit = SimpleNamespace(
            id="m1",
            text="User prefers weekly summaries",
            context="user-correction",
            fact_type="world",
            mentioned_at="2026-12-18T10:00:00Z",
        )

        class ListingClient:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def list_memories(self, **kwargs):
                self.kwargs = kwargs
                return SimpleNamespace(items=[unit])

        fake = ListingClient()
        with mock.patch.dict(os.environ, {"HINDSIGHT_API_KEY": "test-key"}, clear=True), \
                mock.patch.object(hindsight_memory, "_client", return_value=fake):
            expected_bank = hindsight_memory.bank_id()
            response = self.client.get("/memories")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["text"], "User prefers weekly summaries")
        self.assertEqual(data[0]["type"], "Correction")
        self.assertEqual(data[0]["time"], "2026-12-18T10:00:00Z")
        self.assertEqual(fake.kwargs["bank_id"], expected_bank)


if __name__ == "__main__":
    unittest.main(verbosity=2)
