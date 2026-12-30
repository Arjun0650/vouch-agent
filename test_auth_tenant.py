import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from fastapi.testclient import TestClient

import db
from backend.auth import encode_jwt
from backend.database import datasets as datasets_db
from backend.database import history as history_db
from backend.database.schema import init_dashboard_schema
from backend.services.consent import require_explicit_consent
from main import app


class AuthAndTenantTests(unittest.TestCase):
    SECRET = "test-vouch-jwt-secret"

    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "auth_test.db"
        db.init_db()
        init_dashboard_schema()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        self._tmp.cleanup()

    def _token(self, business_id="biz-a", user_id="user-1", permissions=None, exp_offset=3600):
        payload = {
            "user_id": user_id,
            "business_id": business_id,
            "role": "analyst",
            "permissions": permissions if permissions is not None else ["ai:read", "ai:chat", "datasets:read"],
            "exp": time.time() + exp_offset,
        }
        return encode_jwt(payload, self.SECRET)

    def test_auth_required_when_enabled(self) -> None:
        with mock.patch.dict(os.environ, {"VOUCH_AUTH_ENABLED": "true", "VOUCH_JWT_SECRET": self.SECRET}):
            res = self.client.get("/datasets")
            self.assertEqual(res.status_code, 401)

            bad = self.client.get("/datasets", headers={"Authorization": "Bearer invalid.token.here"})
            self.assertEqual(bad.status_code, 401)

            expired = self._token(exp_offset=-10)
            exp_res = self.client.get("/datasets", headers={"Authorization": f"Bearer {expired}"})
            self.assertEqual(exp_res.status_code, 401)

    def test_permission_enforced(self) -> None:
        token = self._token(permissions=["ai:read"])
        with mock.patch.dict(os.environ, {"VOUCH_AUTH_ENABLED": "true", "VOUCH_JWT_SECRET": self.SECRET}):
            res = self.client.post(
                "/agent/chat",
                json={"message": "hello"},
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(res.status_code, 403)

    def test_tenant_isolation_for_conversations_and_datasets(self) -> None:
        conv_id = history_db.create_conversation(None, None, "Tenant A Secret", business_id="biz-a")
        try:
            token_b = self._token(business_id="biz-b")
            with mock.patch.dict(os.environ, {"VOUCH_AUTH_ENABLED": "true", "VOUCH_JWT_SECRET": self.SECRET}):
                res = self.client.get(
                    f"/history/{conv_id}",
                    headers={"Authorization": f"Bearer {token_b}"},
                )
                self.assertEqual(res.status_code, 404)

            self.assertIsNone(datasets_db.get_dataset(-999, business_id="biz-b"))
        finally:
            history_db.delete_conversation(conv_id)

    def test_explicit_consent_gate(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            require_explicit_consent(False, "create_draft_bill")
        self.assertEqual(ctx.exception.status_code, 403)
        require_explicit_consent(True, "create_draft_bill")


if __name__ == "__main__":
    unittest.main()
