"""
Pacifica Ed25519 signing implementation.

Exact implementation per https://docs.pacifica.fi/api-documentation/api/signing/implementation
Aligned with official Pacifica Python SDK (github.com/pacifica-fi/python-sdk).

Flow:
  1. Build payload: {timestamp, expiry_window, type, data: {...operation_data}}
  2. Recursive sort ALL keys alphabetically (all nesting levels)
  3. Compact JSON: json.dumps(sorted, separators=(',', ':'))
  4. Sign UTF-8 bytes with Ed25519 keypair (solders)
  5. Encode signature as base58
  6. Final request: {account, signature, timestamp, expiry_window, ...data_fields}
     NOTE: data fields are FLATTENED to top level (not nested under "data")

Agent wallet mode:
  - The AGENT keypair signs the message (not the master)
  - The final request carries account=master_pubkey, agent_wallet=agent_pubkey
  - This allows delegated trading without giving away the master key
"""

from __future__ import annotations

import json
import time
from typing import Any

import base58
from solders.keypair import Keypair

from exchange.constants import DEFAULT_EXPIRY_WINDOW


def load_keypair(private_key: str) -> Keypair:
    """Load Ed25519 keypair from base58-encoded private key."""
    return Keypair.from_bytes(base58.b58decode(private_key))


def load_keypair_from_base58(private_key: str) -> Keypair:
    """Load Ed25519 keypair from base58-encoded private key string (SDK style)."""
    return Keypair.from_base58_string(private_key)


def get_public_key(keypair: Keypair) -> str:
    """Get base58 public key string from keypair."""
    return str(keypair.pubkey())


def _sort_json_keys(value: Any) -> Any:
    """Recursively sort all JSON keys alphabetically at every level."""
    if isinstance(value, dict):
        return {k: _sort_json_keys(v) for k, v in sorted(value.items())}
    elif isinstance(value, list):
        return [_sort_json_keys(item) for item in value]
    return value


def _compact_json(data: Any) -> str:
    """
    Compact JSON with no whitespace.
    separators=(',', ':') ensures no spaces after , or :
    """
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _normalize_value(v: Any) -> Any:
    """
    Normalize Python values to match Pacifica's JSON expectations.
    - bool → lowercase (json.dumps handles this)
    - None → null (json.dumps handles this)
    - numbers stay as-is
    """
    if isinstance(v, dict):
        return {k: _normalize_value(val) for k, val in v.items()}
    elif isinstance(v, list):
        return [_normalize_value(item) for item in v]
    return v


def sign_raw(
    keypair: Keypair,
    operation_type: str,
    operation_data: dict[str, Any],
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> tuple[str, str]:
    """
    Low-level sign: returns (compact_message, base58_signature).

    Matches the official SDK's sign_message() exactly:
      header = {type, timestamp, expiry_window}
      payload = operation_data
      message = sort_json_keys({**header, data: payload}) → compact JSON
    """
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1_000)

    data_to_sign = {
        "timestamp": timestamp_ms,
        "expiry_window": expiry_window,
        "type": operation_type,
        "data": _normalize_value(operation_data),
    }

    sorted_payload = _sort_json_keys(data_to_sign)
    compact = _compact_json(sorted_payload)

    message_bytes = compact.encode("utf-8")
    signature = keypair.sign_message(message_bytes)
    sig_b58 = base58.b58encode(bytes(signature)).decode("ascii")

    return compact, sig_b58


def sign_payload(
    keypair: Keypair,
    operation_type: str,
    operation_data: dict[str, Any],
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
    master_pubkey: str | None = None,
) -> dict[str, Any]:
    """
    Sign a Pacifica API request.

    Returns the FINAL request payload ready to POST, with:
      - account, signature, timestamp at top level
      - operation_data fields FLATTENED to top level
      - builder_code included if present in operation_data

    Args:
        keypair: Ed25519 keypair (master OR agent wallet)
        operation_type: e.g. "create_market_order", "create_order"
        operation_data: the operation-specific fields
        expiry_window: ms, defaults to 5000
        timestamp_ms: override timestamp (for testing), defaults to now
        master_pubkey: if set, keypair is an AGENT wallet signing on behalf
                       of this master account. account=master, agent_wallet=keypair.
    """
    if timestamp_ms is None:
        timestamp_ms = int(time.time() * 1_000)

    _, sig_b58 = sign_raw(
        keypair=keypair,
        operation_type=operation_type,
        operation_data=operation_data,
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
    )

    signer_pubkey = str(keypair.pubkey())

    if master_pubkey:
        # Agent wallet mode: agent signs, but account is the master
        account = master_pubkey
        agent_wallet = signer_pubkey
    else:
        # Direct mode: keypair is the master
        account = signer_pubkey
        agent_wallet = None

    request: dict[str, Any] = {
        "account": account,
        "signature": sig_b58,
        "timestamp": timestamp_ms,
        "expiry_window": expiry_window,
        **operation_data,  # FLATTENED, not nested under "data"
    }
    # Only include agent_wallet when in agent mode (matches TS signer behavior)
    if agent_wallet is not None:
        request["agent_wallet"] = agent_wallet

    return request


def sign_builder_code_approval(
    keypair: Keypair,
    builder_code: str,
    max_fee_rate: str = "0.001",
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """
    Sign a builder code approval request.
    Endpoint: POST /api/v1/account/builder_codes/approve
    """
    return sign_payload(
        keypair=keypair,
        operation_type="approve_builder_code",
        operation_data={
            "builder_code": builder_code,
            "max_fee_rate": max_fee_rate,
        },
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
    )


def sign_builder_code_revoke(
    keypair: Keypair,
    builder_code: str,
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """
    Sign a builder code revoke request.
    Endpoint: POST /api/v1/account/builder_codes/revoke
    """
    return sign_payload(
        keypair=keypair,
        operation_type="revoke_builder_code",
        operation_data={"builder_code": builder_code},
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
    )


# ── agent wallet signing ──


def sign_bind_agent_wallet(
    master_keypair: Keypair,
    agent_wallet_pubkey: str,
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """
    Sign a bind_agent_wallet request. The MASTER keypair signs this.
    Endpoint: POST /agent/bind
    """
    return sign_payload(
        keypair=master_keypair,
        operation_type="bind_agent_wallet",
        operation_data={"agent_wallet": agent_wallet_pubkey},
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
    )


def sign_revoke_agent_wallet(
    master_keypair: Keypair,
    agent_wallet_pubkey: str,
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """
    Sign a revoke_agent_wallet request. The MASTER keypair signs this.
    Endpoint: POST /agent/revoke
    """
    return sign_payload(
        keypair=master_keypair,
        operation_type="revoke_agent_wallet",
        operation_data={"agent_wallet": agent_wallet_pubkey},
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
    )


def sign_as_agent(
    agent_keypair: Keypair,
    master_pubkey: str,
    operation_type: str,
    operation_data: dict[str, Any],
    expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """
    Sign any operation as an agent wallet on behalf of a master account.

    The agent keypair signs the message, but the final request carries:
      account = master_pubkey
      agent_wallet = agent_keypair.pubkey()

    This is the core of the Privy agent wallet pattern:
    user's master wallet retains custody, our server's agent wallet executes hedges.
    """
    return sign_payload(
        keypair=agent_keypair,
        operation_type=operation_type,
        operation_data=operation_data,
        expiry_window=expiry_window,
        timestamp_ms=timestamp_ms,
        master_pubkey=master_pubkey,
    )
