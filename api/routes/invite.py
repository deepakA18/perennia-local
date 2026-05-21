"""
Invite-code gate for /app access.

Stateless HMAC-signed bearer tokens. No DB, no per-user tracking.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from api.lib.config import get_settings
from api.lib.rate_limit import FixedWindowRateLimiter

logger = logging.getLogger(__name__)
router = APIRouter()

# 3 attempts per minute per IP — brute-force guard for /auth/invite
_RATE_LIMITER = FixedWindowRateLimiter(window_ms=60_000, max_requests=3)

_DEV_SIGNING_KEY_CACHE: str | None = None


def _get_signing_key() -> str:
    """Return the HMAC key for invite tokens.

    Prod: requires INVITE_SIGNING_KEY env. Dev: generates one random per-process
    value (logged once); all tokens invalidate on restart.
    """
    global _DEV_SIGNING_KEY_CACHE
    settings = get_settings()
    if settings.INVITE_SIGNING_KEY:
        return settings.INVITE_SIGNING_KEY
    if _DEV_SIGNING_KEY_CACHE is None:
        _DEV_SIGNING_KEY_CACHE = secrets.token_urlsafe(32)
        logger.warning(
            "INVITE_SIGNING_KEY not set — using process-random key. "
            "All invite tokens will invalidate on restart. Set INVITE_SIGNING_KEY in prod."
        )
    return _DEV_SIGNING_KEY_CACHE


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _sign_invite_token(key: str, ttl_seconds: int) -> str:
    payload = {"exp": int(time.time()) + ttl_seconds}
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def _verify_invite_token(key: str, token: str) -> bool:
    try:
        body, sig_b64 = token.rsplit(".", 1)
        expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).digest()
        given = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected, given):
            return False
        payload = json.loads(_b64url_decode(body))
        return int(payload.get("exp", 0)) > int(time.time())
    except Exception:
        return False


def _client_key(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for") or ""
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class InviteBody(BaseModel):
    code: str


@router.post("/auth/invite")
async def redeem_invite(request: Request, body: InviteBody) -> Any:
    decision = await _RATE_LIMITER.acheck(f"invite:{_client_key(request)}")
    if not decision.allowed:
        return JSONResponse(
            status_code=429,
            content={"code": "rate_limited", "message": "Too many attempts. Try again in a minute."},
            headers={"Retry-After": str(decision.retry_after_sec)},
        )

    settings = get_settings()
    expected = settings.INVITE_CODE
    submitted = (body.code or "").strip()

    if not hmac.compare_digest(submitted.encode(), expected.encode()):
        return JSONResponse(
            status_code=401,
            content={"code": "invalid_invite", "message": "Invalid invite code"},
        )

    token = _sign_invite_token(_get_signing_key(), settings.INVITE_TOKEN_TTL_SEC)
    return {"token": token, "expires_in": settings.INVITE_TOKEN_TTL_SEC}


@router.get("/auth/invite/verify")
async def verify_invite(authorization: str | None = Header(default=None)) -> Any:
    if not authorization or not authorization.lower().startswith("bearer "):
        return JSONResponse(status_code=401, content={"ok": False})
    token = authorization[7:].strip()
    if not _verify_invite_token(_get_signing_key(), token):
        return JSONResponse(status_code=401, content={"ok": False})
    return {"ok": True}
