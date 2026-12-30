"""AI-14 offline tests: repository, JWKS/auth, consent v2, job leases, portals, processing.

Uses isolated temporary SQLite databases and synthetic/mocked providers only.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

import db
from backend.auth import (
    AuthContext,
    JWKSCache,
    verify_asymmetric_jwt,
)
from backend.database.repository import get_repository
from backend.database.schema import SCHEMA_VERSION, init_dashboard_schema
from backend.services.consent import (
    get_consent_record,
    require_scoped_consent,
    set_consent_record,
)
from backend.services.portal import portal_has_capability, require_portal_capability
from backend.services.proactive_jobs import (
    cancel_job,
    claim_job,
    get_job,
    recover_expired_leases,
    run_monitoring_job,
)
from backend.services.processing import (
    extract_document_draft,
    redact_sensitive_text,
    transcribe_voice_draft,
)


def _b64(data: dict | bytes) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode("utf-8") if isinstance(data, dict) else data
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _fake_jwt(header: dict, payload: dict, sig: bytes = b"sig") -> str:
    return f"{_b64(header)}.{_b64(payload)}.{_b64(sig)}"


class AI14ProductionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_db = db.DB_PATH
        self._old_hs = os.environ.get("HINDSIGHT_API_KEY")
        os.environ["HINDSIGHT_API_KEY"] = ""
        self._tmp = tempfile.TemporaryDirectory()
        db.DB_PATH = Path(self._tmp.name) / "ai14_test.db"
        db.init_db()
        init_dashboard_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._old_db
        if self._old_hs is None:
            os.environ.pop("HINDSIGHT_API_KEY", None)
        else:
            os.environ["HINDSIGHT_API_KEY"] = self._old_hs
        self._tmp.cleanup()

    def test_repository_abstraction_and_schema_version(self) -> None:
        repo = get_repository()
        self.assertEqual(repo.schema_version, SCHEMA_VERSION)
        repo.update_profile("biz-r1", {"timezone": "Asia/Kolkata"})
        self.assertEqual(repo.get_profile("biz-r1")["preferences"]["timezone"], "Asia/Kolkata")
        self.assertEqual(repo.get_profile("biz-r2")["preferences"], {})

        with mock.patch.dict(os.environ, {"VOUCH_DB_BACKEND": "postgres"}):
            with self.assertRaises(RuntimeError):
                get_repository()

    def test_jwks_verification_rotation_and_claim_checks(self) -> None:
        cache = JWKSCache(ttl_seconds=300)
        jwks_calls = {"n": 0}
        keys_by_call = [
            {"keys": [{"kid": "k1", "kty": "RSA"}]},
            {"keys": [{"kid": "k1", "kty": "RSA"}, {"kid": "k2", "kty": "RSA"}]},
        ]

        def fake_fetcher(url: str):
            idx = min(jwks_calls["n"], len(keys_by_call) - 1)
            jwks_calls["n"] += 1
            return keys_by_call[idx]

        def ok_verifier(jwk, alg, signing_input, sig):
            return jwk["kid"] in ("k1", "k2") and sig == b"valid"

        now = time.time()
        base_payload = {
            "sub": "u1",
            "business_id": "biz-1",
            "iss": "https://auth.vouch.local",
            "aud": "vouch-ai",
            "nbf": now - 10,
            "exp": now + 300,
        }

        # First key cached
        tok1 = _fake_jwt({"alg": "RS256", "kid": "k1"}, base_payload, b"valid")
        res1 = verify_asymmetric_jwt(
            tok1,
            jwks_url="https://auth.vouch.local/.well-known/jwks.json",
            expected_issuer="https://auth.vouch.local",
            expected_audience="vouch-ai",
            jwks_cache=cache,
            fetcher=fake_fetcher,
            signature_verifier=ok_verifier,
        )
        self.assertEqual(res1["sub"], "u1")
        self.assertEqual(jwks_calls["n"], 1)

        # Rotated kid triggers cache refresh
        tok2 = _fake_jwt({"alg": "RS256", "kid": "k2"}, base_payload, b"valid")
        res2 = verify_asymmetric_jwt(
            tok2,
            jwks_url="https://auth.vouch.local/.well-known/jwks.json",
            expected_issuer="https://auth.vouch.local",
            expected_audience="vouch-ai",
            jwks_cache=cache,
            fetcher=fake_fetcher,
            signature_verifier=ok_verifier,
        )
        self.assertEqual(res2["business_id"], "biz-1")
        self.assertEqual(jwks_calls["n"], 2)

        # Reject token-supplied jku header
        tok_jku = _fake_jwt({"alg": "RS256", "kid": "k1", "jku": "https://evil.example/jwks"}, base_payload, b"valid")
        with self.assertRaises(HTTPException) as ctx:
            verify_asymmetric_jwt(
                tok_jku,
                jwks_url="https://auth.vouch.local/.well-known/jwks.json",
                expected_issuer="https://auth.vouch.local",
                expected_audience="vouch-ai",
                jwks_cache=cache,
                fetcher=fake_fetcher,
                signature_verifier=ok_verifier,
            )
        self.assertEqual(ctx.exception.status_code, 401)

        # Reject disallowed algorithm (HS256)
        tok_hs = _fake_jwt({"alg": "HS256", "kid": "k1"}, base_payload, b"valid")
        with self.assertRaises(HTTPException) as ctx:
            verify_asymmetric_jwt(
                tok_hs,
                jwks_url="https://auth.vouch.local/.well-known/jwks.json",
                expected_issuer="https://auth.vouch.local",
                expected_audience="vouch-ai",
                jwks_cache=cache,
                fetcher=fake_fetcher,
                signature_verifier=ok_verifier,
            )
        self.assertEqual(ctx.exception.status_code, 401)

        # Reject wrong issuer, audience, and future nbf
        for bad_claims in (
            {**base_payload, "iss": "https://wrong.local"},
            {**base_payload, "aud": "wrong-aud"},
            {**base_payload, "nbf": now + 600},
        ):
            tok_bad = _fake_jwt({"alg": "RS256", "kid": "k1"}, bad_claims, b"valid")
            with self.assertRaises(HTTPException) as ctx:
                verify_asymmetric_jwt(
                    tok_bad,
                    jwks_url="https://auth.vouch.local/.well-known/jwks.json",
                    expected_issuer="https://auth.vouch.local",
                    expected_audience="vouch-ai",
                    jwks_cache=cache,
                    fetcher=fake_fetcher,
                    signature_verifier=ok_verifier,
                )
            self.assertEqual(ctx.exception.status_code, 401)

    def test_consent_v2_lifecycle_and_epoch_invalidation(self) -> None:
        # Unknown consent does NOT imply granted
        self.assertEqual(get_consent_record("biz-c", "background_job").status, "unknown")
        with self.assertRaises(HTTPException) as ctx:
            require_scoped_consent("biz-c", "background_job")
        self.assertEqual(ctx.exception.status_code, 403)

        # Expired consent rejected
        set_consent_record("biz-c", "background_job", "granted", expires_at="2020-01-01 00:00:00")
        self.assertEqual(get_consent_record("biz-c", "background_job").status, "expired")
        with self.assertRaises(HTTPException) as ctx:
            require_scoped_consent("biz-c", "background_job")
        self.assertEqual(ctx.exception.status_code, 403)

        # Granted consent succeeds and captures epoch
        granted = set_consent_record("biz-c", "background_job", "granted", expires_at="2099-01-01 00:00:00")
        epoch0 = granted.revocation_epoch
        require_scoped_consent("biz-c", "background_job", expected_epoch=epoch0)

        # Revoke increments epoch; even re-granting invalidates stale queued job epoch
        set_consent_record("biz-c", "background_job", "revoked")
        ctx_user = AuthContext(user_id="u1", business_id="biz-c", permissions={"ai:read"})
        with self.assertRaises(HTTPException) as ctx:
            run_monitoring_job(
                ctx_user, {"overdue_bills": 1}, "job-stale", consent_granted=True, expected_consent_epoch=epoch0
            )
        self.assertEqual(ctx.exception.status_code, 403)

        set_consent_record("biz-c", "background_job", "granted", expires_at="2099-01-01 00:00:00")
        with self.assertRaises(HTTPException) as ctx:
            require_scoped_consent("biz-c", "background_job", expected_epoch=epoch0)
        self.assertEqual(ctx.exception.status_code, 403)

        # Unavailable consent authority fails closed (503)
        with mock.patch.object(db, "DB_PATH", Path(self._tmp.name) / "missing.db"):
            with self.assertRaises(HTTPException) as ctx:
                require_scoped_consent("biz-c", "background_job")
            self.assertEqual(ctx.exception.status_code, 503)

    def test_concurrent_job_claiming_recovery_and_cancel(self) -> None:
        def try_claim(worker: str):
            return claim_job("biz-w", "key-claim", owner_id=worker, lease_seconds=60)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(try_claim, ["w1", "w2", "w3", "w4"]))
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1)

        # Simulate expired lease -> recovery returns job to pending
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE ai_jobs SET lease_expires_at = '2020-01-01 00:00:00' WHERE business_id = 'biz-w' AND idempotency_key = 'key-claim'"
            )
        recovered = recover_expired_leases("biz-w")
        self.assertEqual(recovered, 1)
        self.assertEqual(get_job("biz-w", "key-claim")["status"], "pending")

        # Cancel job
        cancelled = cancel_job("biz-w", "key-claim")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(claim_job("biz-w", "key-claim", owner_id="w5"))

    def test_portal_capability_boundaries(self) -> None:
        self.assertTrue(portal_has_capability("business", "project_feasibility"))
        self.assertTrue(portal_has_capability("company", "procurement_intelligence"))
        self.assertTrue(portal_has_capability("ca", "document_completeness"))
        self.assertTrue(portal_has_capability("admin", "ai_usage_metrics"))
        self.assertFalse(portal_has_capability("admin", "financial_guidance"))
        with self.assertRaises(HTTPException) as ctx:
            require_portal_capability("admin", "project_feasibility")
        self.assertEqual(ctx.exception.status_code, 403)

    def test_document_and_voice_processing_validation_and_redaction(self) -> None:
        redacted = redact_sensitive_text("PAN ABCDE1234F api_key=supersecret123")
        self.assertNotIn("ABCDE1234F", redacted)
        self.assertNotIn("supersecret123", redacted)

        set_consent_record("biz-d", "document_processing", "granted", expires_at="2099-01-01 00:00:00")
        unavail = extract_document_draft("biz-d", "ca", "inv.pdf", "application/pdf", b"%PDF-1.4")
        self.assertEqual(unavail.status, "unavailable")

        extracted = extract_document_draft(
            "biz-d",
            "ca",
            "inv.pdf",
            "application/pdf",
            b"%PDF-1.4",
            extractor=lambda f, m, d: {"vendor": "ABC Traders", "note": "PAN ABCDE1234F"},
            idempotency_key="doc-1",
        )
        self.assertEqual(extracted.status, "draft_extracted")
        self.assertNotIn("ABCDE1234F", extracted.fields["note"])

        voice = transcribe_voice_draft(
            "biz-d",
            "business",
            "audio/wav",
            b"RIFF",
            transcriber=lambda m, d: "Draft bill for ABC Traders",
            idempotency_key="voice-1",
        )
        self.assertEqual(voice.kind, "voice")
        self.assertEqual(voice.fields["transcript"], "Draft bill for ABC Traders")

        with self.assertRaises(ValueError):
            extract_document_draft("biz-d", "ca", "bad.exe", "application/octet-stream", b"MZ")


if __name__ == "__main__":
    unittest.main()
