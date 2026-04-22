"""
Authentication — Privy JWT verification and user resolution.

Port of backend/src/lib/auth.ts.
Verifies ES256 JWTs using PRIVY_JWT_VERIFICATION_KEY PEM, resolves
Privy user IDs to canonical agent wallet addresses via UserWalletMapping.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric import utils as asym_utils
from fastapi import Request
from sqlalchemy import select

from db.models import UserWalletMapping
from db.session import get_session_factory

logger = logging.getLogger(__name__)


class AuthError(Exception):
    def __init__(self, message: str, code: str = "unauthorized", status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass
class AuthIdentity:
    user_id: str
    claims: dict[str, Any]
    raw: Any = None


def is_auth_enabled() -> bool:
    return bool(os.environ.get("PRIVY_APP_ID"))


def is_anonymous_user(user: str | None) -> bool:
    return isinstance(user, str) and user.startswith("anon-")


def _base64url_decode(segment: str) -> bytes:
    normalized = segment.replace("-", "+").replace("_", "/")
    padding = len(normalized) % 4
    if padding:
        normalized += "=" * (4 - padding)
    return base64.b64decode(normalized)


def _decode_jwt(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("Malformed bearer token", "invalid_token", 401)

    header = json.loads(_base64url_decode(parts[0]))
    claims = json.loads(_base64url_decode(parts[1]))
    signature = _base64url_decode(parts[2])
    signing_input = f"{parts[0]}.{parts[1]}".encode()

    return {
        "header": header,
        "claims": claims,
        "signing_input": signing_input,
        "signature": signature,
    }


def _verify_jwt_with_pem(token: str) -> AuthIdentity:
    """Verify ES256 JWT using the PRIVY_JWT_VERIFICATION_KEY PEM."""
    verification_key = os.environ.get("PRIVY_JWT_VERIFICATION_KEY", "").replace("\\n", "\n")
    if not verification_key:
        raise AuthError(
            "Backend auth is enabled but PRIVY_JWT_VERIFICATION_KEY is missing",
            "auth_misconfigured", 500,
        )

    decoded = _decode_jwt(token)
    if decoded["header"].get("alg") != "ES256":
        raise AuthError("Unsupported JWT algorithm", "invalid_token", 401)

    # Load the EC public key
    public_key = serialization.load_pem_public_key(verification_key.encode())
    if not isinstance(public_key, ec.EllipticCurvePublicKey):
        raise AuthError("Verification key is not an EC key", "auth_misconfigured", 500)

    # Convert JOSE signature (r||s raw 64 bytes) to DER for cryptography lib
    sig_bytes = decoded["signature"]
    if len(sig_bytes) != 64:
        raise AuthError("Invalid JWT signature length", "invalid_token", 401)

    r = int.from_bytes(sig_bytes[:32], "big")
    s = int.from_bytes(sig_bytes[32:], "big")
    der_sig = asym_utils.encode_dss_signature(r, s)

    try:
        public_key.verify(der_sig, decoded["signing_input"], ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise AuthError("Invalid bearer token signature", "invalid_token", 401)

    claims = decoded["claims"]
    now = int(time.time())
    if isinstance(claims.get("exp"), (int, float)) and claims["exp"] < now:
        raise AuthError("Bearer token has expired", "invalid_token", 401)
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise AuthError("Bearer token is missing subject", "invalid_token", 401)

    return AuthIdentity(user_id=claims["sub"], claims=claims, raw=claims)


def _get_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header[7:].strip()
    return token if token else None


async def authenticate_request(request: Request) -> AuthIdentity | None:
    """Authenticate a request via Bearer token. Returns None if no token present."""
    # Check cache on request state
    if hasattr(request.state, "auth_identity"):
        return request.state.auth_identity

    token = _get_bearer_token(request)
    if not token:
        request.state.auth_identity = None
        return None

    identity = _verify_jwt_with_pem(token)
    request.state.auth_identity = identity
    return identity


async def authenticate_bearer_token(token: str) -> AuthIdentity:
    """Verify a Bearer token directly (for WebSocket auth)."""
    return _verify_jwt_with_pem(token)


async def resolve_agent_wallet(privy_user_id: str) -> str | None:
    """Look up the agent wallet address for a Privy user ID."""
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(UserWalletMapping.agent_wallet)
            .where(UserWalletMapping.privy_user_id == privy_user_id)
        )
        row = result.scalar_one_or_none()
        return row if row else None


async def require_authorized_user(
    request: Request,
    requested_user: str | None = None,
) -> str | None:
    """
    Authenticate and return the canonical user (agent wallet address).
    If auth disabled, returns requested_user as-is.
    If wallet mapping exists, returns agent_wallet; otherwise falls back to privy_user_id.
    """
    if not is_auth_enabled():
        return requested_user

    if is_anonymous_user(requested_user):
        return requested_user

    identity = await authenticate_request(request)

    # No token — on testnet allow request to proceed
    if not identity:
        return requested_user

    # Resolve canonical user
    try:
        agent_wallet = await resolve_agent_wallet(identity.user_id)
    except Exception:
        agent_wallet = None
    canonical_user = agent_wallet or identity.user_id

    # Verify requested_user belongs to authenticated identity
    if requested_user:
        is_own_privy = requested_user == identity.user_id
        is_own_wallet = agent_wallet is not None and requested_user == agent_wallet
        if not is_own_privy and not is_own_wallet:
            raise AuthError("Authenticated user does not match requested user", "forbidden", 403)

    return canonical_user


async def resolve_requested_user(
    request: Request,
    requested_user: str | None = None,
) -> str | None:
    """Resolve the canonical user for a request, auto-detecting from token if needed."""
    if not is_auth_enabled():
        return requested_user

    if requested_user:
        return await require_authorized_user(request, requested_user)

    identity = await authenticate_request(request)
    if not identity:
        return None

    agent_wallet = await resolve_agent_wallet(identity.user_id)
    return agent_wallet or identity.user_id


async def create_privy_server_wallet() -> tuple[str, str]:
    """
    Create a Privy server-managed Solana wallet via the Privy API.
    Returns (privy_wallet_id, solana_address).

    Docs: https://docs.privy.io/guide/server/wallets/creation
    POST https://auth.privy.io/api/v1/wallets
    """
    app_id = os.environ.get("PRIVY_APP_ID", "")
    app_secret = os.environ.get("PRIVY_APP_SECRET", "")
    if not app_id or not app_secret:
        raise AuthError("PRIVY_APP_ID or PRIVY_APP_SECRET not configured", "auth_misconfigured", 500)

    credentials = base64.b64encode(f"{app_id}:{app_secret}".encode()).decode()

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            "https://auth.privy.io/api/v1/wallets",
            headers={
                "Authorization": f"Basic {credentials}",
                "privy-app-id": app_id,
                "Content-Type": "application/json",
            },
            json={"chain_type": "solana"},
        )

    if response.status_code not in (200, 201):
        body = response.text
        logger.error("Privy wallet creation failed %s: %s", response.status_code, body)
        raise AuthError(
            f"Privy wallet creation failed ({response.status_code}): {body}",
            "privy_error", 502,
        )

    data: dict[str, Any] = response.json()
    wallet_id: str = data["id"]
    address: str = data["address"]
    logger.info("Created Privy server wallet %s → %s", wallet_id, address)
    return wallet_id, address
