"""Authentication, tenant context, and permission checks for Vouch AI.

Supports HS256 JWT verification using Python's standard library (no extra
dependencies). When VOUCH_AUTH_ENABLED is not 'true', local development
requests default to a single local business context unless a Bearer token
is explicitly supplied.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set

from fastapi import Depends, HTTPException, Request


@dataclass(frozen=True)
class AuthContext:
    user_id: str
    business_id: str
    role: str = "member"
    permissions: Set[str] = field(default_factory=set)
    portal: str = "main"

    def has_permission(self, permission: str) -> bool:
        return "*" in self.permissions or permission in self.permissions


LOCAL_DEFAULT_CONTEXT = AuthContext(
    user_id="local-user",
    business_id="vouch-ai-business",
    role="owner",
    permissions={"*"},
    portal="local",
)


def auth_enabled() -> bool:
    return os.getenv("VOUCH_AUTH_ENABLED", "false").strip().lower() in ("1", "true", "yes")


def _jwt_secret() -> str:
    return os.getenv("VOUCH_JWT_SECRET", "").strip()


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_jwt(payload: Dict[str, Any], secret: str) -> str:
    """Create an HS256 JWT (primarily for testing and local tooling)."""
    header = {"alg": "HS256", "typ": "JWT"}
    h_seg = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_seg = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_seg}.{p_seg}.{_b64url_encode(sig)}"


def decode_jwt(token: str, secret: str) -> Dict[str, Any]:
    """Verify an HS256 JWT and return its payload."""
    if not secret:
        raise HTTPException(status_code=500, detail="Authentication secret is not configured.")
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid authentication token format.")
    h_seg, p_seg, s_seg = parts
    try:
        header = json.loads(_b64url_decode(h_seg))
        if header.get("alg") != "HS256":
            raise HTTPException(status_code=401, detail="Unsupported token algorithm.")
        signing_input = f"{h_seg}.{p_seg}".encode("ascii")
        expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(s_seg)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise HTTPException(status_code=401, detail="Invalid token signature.")
        payload = json.loads(_b64url_decode(p_seg))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Malformed authentication token.")

    exp = payload.get("exp")
    if exp is not None and time.time() > float(exp):
        raise HTTPException(status_code=401, detail="Authentication token has expired.")
    return payload


def _context_from_payload(payload: Dict[str, Any]) -> AuthContext:
    user_id = str(payload.get("user_id") or payload.get("sub") or "").strip()
    business_id = str(payload.get("business_id") or "").strip()
    if not user_id or not business_id:
        raise HTTPException(
            status_code=401,
            detail="Token must include user_id (or sub) and business_id.",
        )
    perms_raw = payload.get("permissions") or []
    if isinstance(perms_raw, str):
        permissions = {p.strip() for p in perms_raw.split(",") if p.strip()}
    else:
        permissions = {str(p).strip() for p in perms_raw if str(p).strip()}
    return AuthContext(
        user_id=user_id,
        business_id=business_id,
        role=str(payload.get("role") or "member"),
        permissions=permissions or {"ai:read", "ai:chat", "datasets:read", "datasets:write"},
        portal=str(payload.get("portal") or "main"),
    )


def get_auth_context(request: Request) -> AuthContext:
    """FastAPI dependency returning the authenticated tenant/user context."""
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        payload = decode_jwt(token, _jwt_secret())
        return _context_from_payload(payload)

    if auth_enabled():
        raise HTTPException(status_code=401, detail="Authentication required.")

    return LOCAL_DEFAULT_CONTEXT


def require_permission(permission: str) -> Callable[[AuthContext], AuthContext]:
    """FastAPI dependency enforcing a specific permission on the current user."""

    def _checker(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if not ctx.has_permission(permission):
            raise HTTPException(
                status_code=403,
                detail=f"Missing required permission: {permission}",
            )
        return ctx

    return _checker
