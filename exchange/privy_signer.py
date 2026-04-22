"""
Sign Pacifica API payloads using a Privy server wallet.

Used for per-user operations (builder code approval) where we need the
user's agent wallet to sign on behalf of their master account — without
ever holding the private key locally.

Flow:
  1. Build Pacifica's canonical message (same sort+compact as signer.py)
  2. Send raw bytes to Privy's signMessage RPC for the agent wallet
  3. Base58-encode the returned Ed25519 signature
  4. POST the signed payload to Pacifica
"""

from __future__ import annotations

import base64
import logging
import os
import time
from typing import Any

import base58
import httpx

from exchange.constants import DEFAULT_EXPIRY_WINDOW, TESTNET_REST_URL
from exchange.signer import _compact_json, _normalize_value, _sort_json_keys

logger = logging.getLogger(__name__)


def _privy_credentials() -> tuple[str, str]:
    app_id = os.environ.get("PRIVY_APP_ID", "")
    app_secret = os.environ.get("PRIVY_APP_SECRET", "")
    return app_id, app_secret


async def _sign_bytes_via_privy(wallet_id: str, message_bytes: bytes) -> str:
    """
    Call Privy's signMessage RPC for a server wallet.
    Returns the Ed25519 signature as a base58-encoded string.
    """
    app_id, app_secret = _privy_credentials()
    if not app_id or not app_secret:
        raise RuntimeError("PRIVY_APP_ID / PRIVY_APP_SECRET not configured")

    credentials = base64.b64encode(f"{app_id}:{app_secret}".encode()).decode()
    message_b64 = base64.b64encode(message_bytes).decode("ascii")

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"https://auth.privy.io/api/v1/wallets/{wallet_id}/rpc",
            headers={
                "Authorization": f"Basic {credentials}",
                "privy-app-id": app_id,
                "Content-Type": "application/json",
            },
            json={
                "method": "signMessage",
                "params": {"message": message_b64, "encoding": "base64"},
            },
        )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"Privy signMessage failed ({response.status_code}): {response.text}"
        )

    data: dict[str, Any] = response.json()
    # Privy returns { data: { signature: "<base64>" } } or { signature: "<base64>" }
    sig_raw: str = (
        data.get("signature")
        or (data.get("data") or {}).get("signature", "")
    )
    if not sig_raw:
        raise RuntimeError(f"Privy signMessage returned no signature: {data}")

    sig_bytes = base64.b64decode(sig_raw)
    return base58.b58encode(sig_bytes).decode("ascii")


async def build_signed_pacifica_payload(
    wallet_id: str,
    agent_address: str,
    master_pubkey: str,
    operation_type: str,
    operation_data: dict[str, Any],
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
) -> dict[str, Any]:
    """
    Build a Pacifica-signed request payload using a Privy server wallet.

    The agent wallet signs on behalf of the master account (same pattern
    as the HedgeEngine, but signing happens via Privy instead of local keypair).
    """
    timestamp_ms = int(time.time() * 1_000)

    data_to_sign = {
        "timestamp": timestamp_ms,
        "expiry_window": expiry_window,
        "type": operation_type,
        "data": _normalize_value(operation_data),
    }
    compact = _compact_json(_sort_json_keys(data_to_sign))
    message_bytes = compact.encode("utf-8")

    sig_b58 = await _sign_bytes_via_privy(wallet_id, message_bytes)

    return {
        "account": master_pubkey,
        "agent_wallet": agent_address,
        "signature": sig_b58,
        "timestamp": timestamp_ms,
        "expiry_window": expiry_window,
        **operation_data,   # flattened to top level per Pacifica spec
    }


async def approve_builder_code_for_user(
    agent_wallet_privy_id: str,
    agent_wallet_address: str,
    master_wallet: str,
    builder_code: str,
    fee_rate: str = "0.0001",
    api_url: str = TESTNET_REST_URL,
) -> bool:
    """
    Approve builder code for a user's master account.

    Called once per new user after their agent wallet is created.
    Non-blocking: logs errors but never raises (registration must still succeed).
    """
    try:
        payload = await build_signed_pacifica_payload(
            wallet_id=agent_wallet_privy_id,
            agent_address=agent_wallet_address,
            master_pubkey=master_wallet,
            operation_type="approve_builder_code",
            operation_data={"builder_code": builder_code, "max_fee_rate": fee_rate},
        )

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{api_url.rstrip('/')}/account/builder_codes/approve",
                json=payload,
                headers={"Content-Type": "application/json"},
            )

        if resp.status_code in (200, 201):
            logger.info(
                "Builder code '%s' approved for master=%s agent=%s",
                builder_code, master_wallet[:8], agent_wallet_address[:8],
            )
            return True

        logger.warning(
            "Builder code approval failed for %s: %s — %s",
            master_wallet[:8], resp.status_code, resp.text,
        )
        return False

    except Exception as exc:
        logger.error(
            "Builder code approval error for %s: %s", master_wallet[:8], exc
        )
        return False
