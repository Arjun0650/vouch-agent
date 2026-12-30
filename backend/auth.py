"""Authentication, JWKS/asymmetric JWT verification, tenant context, and permissions.

Supports:
- HS256 for explicitly configured local development / legacy test mode.
- Configurable asymmetric JWT verification (RS256 / ES256) against a trusted
  JWKS endpoint with bounded caching, key rotation, issuer/audience/nbf/exp
  validation, explicit algorithm allowlisting, and fail-closed rejection of
  token-supplied key URLs (jku/x5u).

NOTE: Do not assume the main Vouch application already exposes a JWKS endpoint.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set

import httpx
from fastapi import Depends, HTTPException, Request

ASYMMETRIC_ALGS = {"RS256", "ES256"}
DEFAULT_JWKS_TTL_SECONDS = 300.0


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


class JWKSCache:
    """Thread-safe bounded cache for trusted JWKS responses with key rotation support."""

    def __init__(self, ttl_seconds: float = DEFAULT_JWKS_TTL_SECONDS) -> None:
        self._lock = threading.Lock()
        self._ttl = max(10.0, ttl_seconds)
        self._keys: Dict[str, Dict[str, Any]] = {}
        self._fetched_at: float = 0.0

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()
            self._fetched_at = 0.0

    def get_key(
        self,
        jwks_url: str,
        kid: str,
        *,
        fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            fresh = (now - self._fetched_at) < self._ttl and bool(self._keys)
            if fresh and kid in self._keys:
                return self._keys[kid]

        # Fetch fresh JWKS when cache is cold, expired, or kid rotated.
        data = fetcher(jwks_url) if fetcher is not None else _fetch_jwks(jwks_url)
        raw_keys = data.get("keys")
        if not isinstance(raw_keys, list):
            raise HTTPException(status_code=503, detail="Invalid JWKS payload from identity provider.")

        parsed = {
            str(k["kid"]): k
            for k in raw_keys
            if isinstance(k, dict) and k.get("kid")
        }
        with self._lock:
            self._keys = parsed
            self._fetched_at = time.time()
            return self._keys.get(kid)


_JWKS_CACHE = JWKSCache()


def _fetch_jwks(url: str) -> Dict[str, Any]:
    with httpx.Client(timeout=5.0) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()


def auth_enabled() -> bool:
    return os.getenv("VOUCH_AUTH_ENABLED", "false").strip().lower() in ("1", "true", "yes")


def _auth_mode() -> str:
    return os.getenv("VOUCH_AUTH_MODE", "hs256_dev").strip().lower()


def _jwt_secret() -> str:
    return os.getenv("VOUCH_JWT_SECRET", "").strip()


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def encode_jwt(payload: Dict[str, Any], secret: str) -> str:
    """Create an HS256 JWT (for local dev and unit tests)."""
    header = {"alg": "HS256", "typ": "JWT"}
    h_seg = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_seg = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{h_seg}.{p_seg}.{_b64url_encode(sig)}"


def _validate_claims(
    payload: Dict[str, Any],
    *,
    expected_issuer: Optional[str] = None,
    expected_audience: Optional[str] = None,
) -> Dict[str, Any]:
    now = time.time()
    exp = payload.get("exp")
    if exp is not None and now > float(exp):
        raise HTTPException(status_code=401, detail="Authentication token has expired.")
    nbf = payload.get("nbf")
    if nbf is not None and now < float(nbf):
        raise HTTPException(status_code=401, detail="Authentication token is not yet valid.")
    if expected_issuer and payload.get("iss") != expected_issuer:
        raise HTTPException(status_code=401, detail="Untrusted token issuer.")
    if expected_audience:
        aud = payload.get("aud")
        aud_list = aud if isinstance(aud, list) else [aud]
        if expected_audience not in aud_list:
            raise HTTPException(status_code=401, detail="Invalid token audience.")
    return payload


def decode_jwt(
    token: str,
    secret: str,
    *,
    expected_issuer: Optional[str] = None,
    expected_audience: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify an HS256 JWT (dev mode) and return its validated payload."""
    if not secret:
        raise HTTPException(status_code=500, detail="Authentication secret is not configured.")
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid authentication token format.")
    h_seg, p_seg, s_seg = parts
    try:
        header = json.loads(_b64url_decode(h_seg))
        if header.get("jku") or header.get("x5u"):
            raise HTTPException(status_code=401, detail="Token-supplied key URLs are forbidden.")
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

    return _validate_claims(payload, expected_issuer=expected_issuer, expected_audience=expected_audience)


def verify_asymmetric_jwt(
    token: str,
    *,
    jwks_url: str,
    expected_issuer: str,
    expected_audience: str,
    allowed_algs: Optional[Set[str]] = None,
    jwks_cache: Optional[JWKSCache] = None,
    fetcher: Optional[Callable[[str], Dict[str, Any]]] = None,
    signature_verifier: Optional[Callable[[Dict[str, Any], str, bytes, bytes], bool]] = None,
) -> Dict[str, Any]:
    """Verify an RS256/ES256 JWT against a trusted JWKS configuration (fail-closed)."""
    if not jwks_url or not jwks_url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise HTTPException(status_code=503, detail="Trusted JWKS URL is not configured.")
    algs = (allowed_algs or ASYMMETRIC_ALGS) & ASYMMETRIC_ALGS
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid authentication token format.")
    h_seg, p_seg, s_seg = parts
    try:
        header = json.loads(_b64url_decode(h_seg))
        if header.get("jku") or header.get("x5u"):
            raise HTTPException(status_code=401, detail="Token-supplied key URLs are forbidden.")
        alg = str(header.get("alg") or "")
        if alg not in algs:
            raise HTTPException(status_code=401, detail="Disallowed token algorithm.")
        kid = str(header.get("kid") or "").strip()
        if not kid:
            raise HTTPException(status_code=401, detail="Token header missing key id (kid).")
        payload = json.loads(_b64url_decode(p_seg))
        sig_bytes = _b64url_decode(s_seg)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Malformed authentication token.")

    cache = jwks_cache or _JWKS_CACHE
    try:
        jwk = cache.get_key(jwks_url, kid, fetcher=fetcher)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Identity JWKS endpoint unavailable.") from exc

    if jwk is None:
        raise HTTPException(status_code=401, detail="Unknown signing key id (kid).")

    signing_input = f"{h_seg}.{p_seg}".encode("ascii")
    if signature_verifier is not None:
        valid = bool(signature_verifier(jwk, alg, signing_input, sig_bytes))
    else:
        # Real cryptographic verification requires optional 'cryptography' package.
        try:
            import cryptography  # noqa: F401
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Asymmetric JWT verification requires the optional 'cryptography' dependency.",
            ) from exc
        raise HTTPException(
            status_code=503,
            detail="JWK-to-key verification handler is not wired until main Vouch JWKS contract is finalized.",
        )

    if not valid:
        raise HTTPException(status_code=401, detail="Invalid asymmetric token signature.")
    return _validate_claims(payload, expected_issuer=expected_issuer, expected_audience=expected_audience)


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
        mode = _auth_mode()
        if mode == "jwks":
            payload = verify_asymmetric_jwt(
                token,
                jwks_url=os.getenv("VOUCH_JWKS_URL", "").strip(),
                expected_issuer=os.getenv("VOUCH_JWT_ISSUER", "").strip(),
                expected_audience=os.getenv("VOUCH_JWT_AUDIENCE", "").strip(),
            )
        else:
            payload = decode_jwt(
                token,
                _jwt_secret(),
                expected_issuer=os.getenv("VOUCH_JWT_ISSUER", "").strip() or None,
                expected_audience=os.getenv("VOUCH_JWT_AUDIENCE", "").strip() or None,
            )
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
