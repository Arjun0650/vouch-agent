"""AI-19 authenticated HTTP transport for Vouch AI <-> Main Vouch Batch 4E routes.

Wraps ``backend.data.batch4e_contract`` clients with:
  - Service/delegated Authorization header propagation (never logs tokens)
  - Portal & CA engagement context headers + capability boundary checks
  - Authoritative main-app consent & revocation-epoch verification (fail closed)
  - Authoritative main-app quota-gate hook (never duplicates quota authority)
  - Cancellation, timeout, and structured error envelope handling
  - Zero automatic retries on Batch 4E read/draft calls (per Batch 4E spec)

Does NOT perform live calls unless explicitly configured with a base URL and
authoritative consent/quota hooks.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

import httpx
from fastapi import HTTPException

from backend.auth import AuthContext
from backend.data.batch4e_contract import (
    AuthoritativeConsentUnavailableError,
    Batch4EDraftClient,
    Batch4EFinancialClient,
    ContractValidationError,
    DEFAULT_TIMEOUT_SECONDS,
    DRAFTS_PREPARE_PATH,
    FINANCIAL_READ_PATH,
    build_financial_read_request,
    validate_draft_request,
    validate_draft_response,
    validate_financial_read_response,
)
from backend.services.portal import normalize_portal, require_portal_capability

READ_CAPABILITY_BY_PORTAL = {
    "business": "financial_guidance",
    "company": "financial_performance",
    "ca": "authorized_client_insights",
    # admin explicitly excluded from unrestricted customer financial reads
}


@dataclass(frozen=True)
class TransportResult:
    ok: bool
    status_code: int
    body: Dict[str, Any]
    request_id: str
    error_code: Optional[str] = None
    retryable: bool = False


class AuthenticatedTransportConfig:
    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        consent_checker: Optional[Callable[[AuthContext, str], bool]] = None,
        quota_checker: Optional[Callable[[AuthContext, str], bool]] = None,
        client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.base_url = (
            base_url if base_url is not None else os.getenv("VOUCH_API_BASE_URL", "")
        ).strip().rstrip("/")
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.consent_checker = consent_checker
        self.quota_checker = quota_checker
        self.client_factory = client_factory


def _build_headers(
    ctx: AuthContext,
    bearer_token: str,
    request_id: str,
    *,
    engagement_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    revocation_epoch: Optional[int] = None,
) -> Dict[str, str]:
    if not bearer_token or not bearer_token.strip():
        raise HTTPException(status_code=401, detail="Authenticated bearer token is required.")
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {bearer_token.strip()}",
        "Content-Type": "application/json",
        "X-Request-Id": request_id,
        "X-Portal": normalize_portal(ctx.portal),
    }
    if engagement_id:
        headers["X-Engagement-Id"] = engagement_id.strip()
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key.strip()
    if revocation_epoch is not None:
        headers["X-Consent-Epoch"] = str(int(revocation_epoch))
    return headers


def _check_authoritative_gates(
    config: AuthenticatedTransportConfig,
    ctx: AuthContext,
    scope: str,
) -> None:
    if config.consent_checker is None:
        raise AuthoritativeConsentUnavailableError(
            "Main Vouch authoritative consent authority is not configured; failing closed."
        )
    if not config.consent_checker(ctx, scope):
        raise HTTPException(
            status_code=403,
            detail=f"Authoritative consent denied or revoked for scope '{scope}'.",
        )
    if config.quota_checker is None:
        raise HTTPException(
            status_code=503,
            detail="Main Vouch authoritative quota gate is unavailable; failing closed.",
        )
    if not config.quota_checker(ctx, scope):
        raise HTTPException(
            status_code=429,
            detail="Authoritative usage quota exceeded.",
        )


def _check_portal_access(ctx: AuthContext, required_action: str, engagement_id: Optional[str]) -> None:
    portal = normalize_portal(ctx.portal)
    if required_action == "financial_read":
        cap = READ_CAPABILITY_BY_PORTAL.get(portal)
        if cap is None:
            raise HTTPException(
                status_code=403,
                detail=f"Portal '{portal}' is not permitted to perform customer financial reads.",
            )
        require_portal_capability(portal, cap)
        if portal == "ca" and not (engagement_id and engagement_id.strip()):
            raise HTTPException(
                status_code=403,
                detail="CA financial reads require an authorized engagement_id.",
            )
    else:
        require_portal_capability(portal, "draft_actions")


class AuthenticatedVouchTransport:
    """Production-compatible authenticated transport for Batch 4E V2 read & V1 draft routes."""

    def __init__(self, config: AuthenticatedTransportConfig) -> None:
        self._config = config

    def financial_read(
        self,
        ctx: AuthContext,
        bearer_token: str,
        kind: str,
        limit: int,
        *,
        period: Optional[Dict[str, str]] = None,
        cursor: Optional[Dict[str, Any]] = None,
        engagement_id: Optional[str] = None,
        revocation_epoch: Optional[int] = None,
        now_ms: Optional[int] = None,
        max_age_ms: Optional[int] = None,
        cancelled: bool = False,
        request_id: Optional[str] = None,
    ) -> TransportResult:
        req_id = request_id or f"req-{uuid.uuid4().hex[:12]}"
        if cancelled:
            return TransportResult(
                ok=False,
                status_code=499,
                body={"version": "v2", "ok": False, "error": {"code": "cancelled", "retryable": False}},
                request_id=req_id,
                error_code="cancelled",
                retryable=False,
            )

        _check_portal_access(ctx, "financial_read", engagement_id)
        _check_authoritative_gates(self._config, ctx, "financial_read")
        body = build_financial_read_request(kind, limit, period=period, cursor=cursor)
        headers = _build_headers(
            ctx,
            bearer_token,
            req_id,
            engagement_id=engagement_id,
            revocation_epoch=revocation_epoch,
        )

        if not self._config.base_url:
            raise ContractValidationError("VOUCH_API_BASE_URL is not configured.", code="unavailable")

        factory = self._config.client_factory or (lambda: httpx.Client(timeout=self._config.timeout_seconds))
        try:
            with factory() as client:
                resp = client.post(f"{self._config.base_url}{FINANCIAL_READ_PATH}", json=body, headers=headers)
                payload = resp.json()
                status_code = int(getattr(resp, "status_code", 200))
        except (TimeoutError, httpx.TimeoutException):
            return TransportResult(
                ok=False,
                status_code=504,
                body={"version": "v2", "ok": False, "error": {"code": "timeout", "retryable": True}},
                request_id=req_id,
                error_code="timeout",
                retryable=True,
            )

        validated = validate_financial_read_response(
            payload,
            expected_requested_kind=kind,
            expected_business_id=ctx.business_id,
            expected_snapshot_id=cursor["snapshotId"] if cursor else None,
            now_ms=now_ms,
            max_age_ms=max_age_ms,
        )
        if validated.get("ok") is False:
            err = validated["error"]
            return TransportResult(
                ok=False,
                status_code=status_code if status_code >= 400 else 502,
                body=validated,
                request_id=req_id,
                error_code=err["code"],
                retryable=bool(err["retryable"]),
            )
        if validated.get("state") == "unavailable":
            return TransportResult(
                ok=False,
                status_code=status_code if status_code >= 400 else 503,
                body=validated,
                request_id=req_id,
                error_code=validated.get("reason", "source_unavailable"),
                retryable=validated.get("reason") == "source_unavailable",
            )
        return TransportResult(ok=True, status_code=status_code, body=validated, request_id=req_id)

    def prepare_draft(
        self,
        ctx: AuthContext,
        bearer_token: str,
        request_body: Dict[str, Any],
        *,
        engagement_id: Optional[str] = None,
        revocation_epoch: Optional[int] = None,
        cancelled: bool = False,
        request_id: Optional[str] = None,
    ) -> TransportResult:
        req_id = request_id or f"draft-{uuid.uuid4().hex[:12]}"
        if cancelled:
            return TransportResult(
                ok=False,
                status_code=499,
                body={"version": "v1", "ok": False, "error": {"code": "unavailable", "retryable": False}},
                request_id=req_id,
                error_code="cancelled",
                retryable=False,
            )

        _check_portal_access(ctx, "draft_actions", engagement_id)
        _check_authoritative_gates(self._config, ctx, "draft_action")
        validate_draft_request(request_body)
        idem_key = request_body.get("requestId")
        headers = _build_headers(
            ctx,
            bearer_token,
            req_id,
            engagement_id=engagement_id,
            idempotency_key=idem_key,
            revocation_epoch=revocation_epoch,
        )

        if not self._config.base_url:
            raise ContractValidationError("VOUCH_API_BASE_URL is not configured.", code="unavailable")

        factory = self._config.client_factory or (lambda: httpx.Client(timeout=self._config.timeout_seconds))
        try:
            with factory() as client:
                resp = client.post(f"{self._config.base_url}{DRAFTS_PREPARE_PATH}", json=request_body, headers=headers)
                payload = resp.json()
                status_code = int(getattr(resp, "status_code", 200))
        except (TimeoutError, httpx.TimeoutException):
            return TransportResult(
                ok=False,
                status_code=504,
                body={"version": "v1", "ok": False, "error": {"code": "unavailable", "retryable": True}},
                request_id=req_id,
                error_code="timeout",
                retryable=True,
            )

        validated = validate_draft_response(
            payload,
            expected_action_kind=request_body["action"]["kind"],
        )
        if validated.get("ok") is False:
            err = validated["error"]
            return TransportResult(
                ok=False,
                status_code=status_code if status_code >= 400 else 400,
                body=validated,
                request_id=req_id,
                error_code=err["code"],
                retryable=bool(err["retryable"]),
            )
        return TransportResult(ok=True, status_code=status_code, body=validated, request_id=req_id)


def make_batch4e_clients(config: AuthenticatedTransportConfig) -> tuple[Batch4EFinancialClient, Batch4EDraftClient]:
    """Convenience accessor preserving Batch4EFinancialClient/Batch4EDraftClient interoperability."""
    fin = Batch4EFinancialClient(
        config.base_url,
        client_factory=config.client_factory,
        timeout_seconds=config.timeout_seconds,
        consent_checker=None,
    )
    draft = Batch4EDraftClient(
        config.base_url,
        client_factory=config.client_factory,
        timeout_seconds=config.timeout_seconds,
        consent_checker=None,
    )
    return fin, draft
