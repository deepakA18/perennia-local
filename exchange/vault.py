"""
Platform vault service — on-chain deposit verification and withdrawal execution.

Port of archive/backend-ts/src/exchange/vault.ts.

Architecture: Privy server-managed agent wallets (one per user).
  - agentWallet = Privy server wallet created by /auth/register
  - masterWallet = user's Phantom EOA

Deposit flow:
  1. Frontend calls POST /collateral/deposit/prepare
  2. buildDepositTransaction builds unsigned SPL TransferChecked: masterWallet → agentWallet ATA
  3. Frontend deserialises, Phantom signs and broadcasts
  4. Frontend calls POST /collateral/deposit/verify
  5. verifyDepositTransaction confirms the on-chain transfer

Withdrawal flow:
  1. Backend calls execute_withdrawal
  2. Builds unsigned tx: agentWallet ATA → masterWallet ATA
  3. Privy signs and broadcasts via REST API
"""

from __future__ import annotations

import base64
import logging
import os
import struct
from typing import Any

import httpx
from solana.rpc.async_api import AsyncClient
from solders.instruction import AccountMeta, Instruction
from solders.message import Message
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import Transaction

logger = logging.getLogger(__name__)

TOKEN_PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ASSOCIATED_TOKEN_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")

# Conservative default — RPC requests should complete in single-digit
# seconds. Without an explicit timeout, solana-py's AsyncClient inherits
# httpx's no-timeout default, so a slow / hung RPC blocks the deposit
# verify or withdrawal flow indefinitely.
RPC_TIMEOUT_SECONDS = 15.0


def _get_rpc_url() -> str:
    """SOLANA_RPC_URL must be set explicitly. Audit fix: the previous
    devnet default was a footgun — a mainnet deploy that forgot to set
    the env var would silently route real custody transactions to
    devnet. We now refuse to default to either network; both must be
    deliberate.
    """
    url = os.environ.get("SOLANA_RPC_URL", "")
    if not url:
        raise RuntimeError(
            "SOLANA_RPC_URL is not set. Configure explicitly — refusing "
            "to default to a network to prevent accidentally signing on "
            "the wrong chain (devnet vs mainnet)."
        )
    return url


def _get_required_mint() -> str:
    """USDP_MINT must be set explicitly. Audit fix: when unset, the
    previous code accepted any token mint, allowing a user to deposit
    a worthless token and have it credited at face value.
    """
    mint = os.environ.get("USDP_MINT", "")
    if not mint:
        raise RuntimeError(
            "USDP_MINT is not set. Configure explicitly — refusing to "
            "accept arbitrary token mints would let users credit their "
            "account with worthless tokens."
        )
    return mint


# ── ATA helpers ──────────────────────────────────────────────────────────────


def get_ata(owner: Pubkey, mint: Pubkey) -> Pubkey:
    """Derive the Associated Token Account address for owner + mint."""
    ata, _bump = Pubkey.find_program_address(
        [bytes(owner), bytes(TOKEN_PROGRAM), bytes(mint)],
        ASSOCIATED_TOKEN_PROGRAM,
    )
    return ata


def _create_ata_idempotent_ix(
    payer: Pubkey,
    ata: Pubkey,
    owner: Pubkey,
    mint: Pubkey,
) -> Instruction:
    """Build a CreateAssociatedTokenAccountIdempotent instruction (index 1)."""
    return Instruction(
        program_id=ASSOCIATED_TOKEN_PROGRAM,
        accounts=[
            AccountMeta(pubkey=payer, is_signer=True, is_writable=True),
            AccountMeta(pubkey=ata, is_signer=False, is_writable=True),
            AccountMeta(pubkey=owner, is_signer=False, is_writable=False),
            AccountMeta(pubkey=mint, is_signer=False, is_writable=False),
            AccountMeta(pubkey=SYSTEM_PROGRAM, is_signer=False, is_writable=False),
            AccountMeta(pubkey=TOKEN_PROGRAM, is_signer=False, is_writable=False),
        ],
        data=bytes([1]),  # CreateIdempotent
    )


def _transfer_checked_ix(
    source: Pubkey,
    mint: Pubkey,
    destination: Pubkey,
    authority: Pubkey,
    raw_amount: int,
    decimals: int,
) -> Instruction:
    """Build a SPL TransferChecked instruction."""
    # Instruction data: opcode(12) + amount(u64 LE) + decimals(u8)
    data = struct.pack("<BQB", 12, raw_amount, decimals)
    return Instruction(
        program_id=TOKEN_PROGRAM,
        accounts=[
            AccountMeta(pubkey=source, is_signer=False, is_writable=True),
            AccountMeta(pubkey=mint, is_signer=False, is_writable=False),
            AccountMeta(pubkey=destination, is_signer=False, is_writable=True),
            AccountMeta(pubkey=authority, is_signer=True, is_writable=False),
        ],
        data=data,
    )


# ── Deposit: build unsigned transaction ──────────────────────────────────────


async def build_deposit_transaction(
    master_wallet_address: str,
    amount: float,
    mint_address: str,
    agent_wallet_address: str,
    decimals: int = 6,
) -> str:
    """
    Build an unsigned SPL TransferChecked transaction:
      masterWallet → agentWallet ATA

    Includes CreateATAIdempotent so the agentWallet's ATA is auto-created
    on the first deposit. Returns the transaction serialized as base64.
    """
    master = Pubkey.from_string(master_wallet_address)
    agent = Pubkey.from_string(agent_wallet_address)
    mint = Pubkey.from_string(mint_address)
    raw_amount = round(amount * (10 ** decimals))

    master_ata = get_ata(master, mint)
    agent_ata = get_ata(agent, mint)

    async with AsyncClient(_get_rpc_url(), timeout=RPC_TIMEOUT_SECONDS) as client:
        resp = await client.get_latest_blockhash(commitment="finalized")
        blockhash = resp.value.blockhash

    # Build instructions
    create_ata_ix = _create_ata_idempotent_ix(master, agent_ata, agent, mint)
    transfer_ix = _transfer_checked_ix(master_ata, mint, agent_ata, master, raw_amount, decimals)

    # Build transaction with master as fee payer
    msg = Message.new_with_blockhash(
        [create_ata_ix, transfer_ix],
        master,
        blockhash,
    )
    tx = Transaction.new_unsigned(msg)

    # Serialize without signatures — Phantom will sign
    tx_bytes = bytes(tx)
    return base64.b64encode(tx_bytes).decode("ascii")


# ── Deposit: verify on-chain ─────────────────────────────────────────────────


async def verify_deposit_transaction(
    tx_signature: str,
    agent_wallet_address: str,
) -> dict[str, Any]:
    """
    Fetch a confirmed Solana transaction and verify it contains an SPL token
    transfer to the user's agentWallet ATA. Returns deposit details or raises.
    """
    async with AsyncClient(_get_rpc_url(), timeout=RPC_TIMEOUT_SECONDS) as client:
        sig = Signature.from_string(tx_signature)
        resp = await client.get_transaction(
            sig,
            encoding="jsonParsed",
            commitment="confirmed",
            max_supported_transaction_version=0,
        )

    tx_data = resp.value
    if tx_data is None:
        raise Exception("Transaction not found — it may not be confirmed yet")

    meta = tx_data.transaction.meta
    if meta and meta.err:
        raise Exception(f"Transaction failed on-chain: {meta.err}")

    # Extract parsed instructions from the transaction
    agent_pubkey = Pubkey.from_string(agent_wallet_address)
    # Audit fix: required, not optional. See _get_required_mint.
    usdp_mint = _get_required_mint()

    # Get the JSON representation to walk parsed instructions
    tx_json = tx_data.to_json()
    import json
    tx_dict = json.loads(tx_json)

    # Collect all instructions (top-level + inner)
    all_ixs: list[dict[str, Any]] = []
    tx_msg = tx_dict.get("transaction", {}).get("message", {})
    all_ixs.extend(tx_msg.get("instructions", []))
    inner = (tx_dict.get("meta") or {}).get("innerInstructions", [])
    for group in inner:
        all_ixs.extend(group.get("instructions", []))

    for ix in all_ixs:
        parsed = ix.get("parsed")
        if not parsed or not isinstance(parsed, dict):
            continue

        ix_type = parsed.get("type", "")
        info = parsed.get("info", {})
        if ix_type not in ("transfer", "transferChecked"):
            continue

        mint_str: str | None = info.get("mint")
        if not mint_str:
            continue  # native SOL transfer, skip

        mint_pubkey = Pubkey.from_string(mint_str)
        agent_ata = get_ata(agent_pubkey, mint_pubkey)
        destination: str = info.get("destination", "") or info.get("account", "")

        if destination != str(agent_ata):
            continue  # not sent to agent wallet

        authority: str = info.get("authority", "") or info.get("multisigAuthority", "")
        token_amount = info.get("tokenAmount", {})

        if ix_type == "transferChecked":
            raw_amount = int(token_amount.get("amount", "0"))
            ix_decimals = int(token_amount.get("decimals", 6))
        else:
            raw_amount = int(info.get("amount", "0"))
            ix_decimals = 6

        amount = raw_amount / (10 ** ix_decimals)

        if not authority or amount <= 0:
            continue

        # Reject any non-USDP mint. (USDP_MINT is required at this point —
        # _get_required_mint raised earlier if it was unset.)
        if mint_str != usdp_mint:
            raise Exception(f"Unsupported token mint {mint_str} — only {usdp_mint} accepted")

        return {
            "sender": authority,
            "amount": amount,
            "mint": mint_str,
            "decimals": ix_decimals,
        }

    raise Exception("No valid SPL token transfer to the agent wallet found in this transaction")


# ── Withdrawal: Privy-signed ─────────────────────────────────────────────────


def _get_solana_caip2() -> str:
    """Return the CAIP-2 chain ID for the configured Solana network."""
    rpc = _get_rpc_url()
    is_mainnet = "mainnet" in rpc or "api.solana.com" in rpc
    return (
        "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
        if is_mainnet
        else "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
    )


async def _sign_and_send_solana_transaction(
    wallet_id: str,
    tx_base64: str,
) -> str:
    """
    Sign and broadcast a Solana transaction using a Privy server wallet.
    Returns the Solana transaction signature (base58).
    """
    app_id = os.environ.get("PRIVY_APP_ID", "")
    app_secret = os.environ.get("PRIVY_APP_SECRET", "")
    if not app_id or not app_secret:
        raise Exception("Privy not configured: set PRIVY_APP_ID and PRIVY_APP_SECRET")

    credentials = base64.b64encode(f"{app_id}:{app_secret}".encode()).decode()

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"https://auth.privy.io/api/v1/wallets/{wallet_id}/rpc",
            headers={
                "Authorization": f"Basic {credentials}",
                "privy-app-id": app_id,
                "Content-Type": "application/json",
            },
            json={
                "method": "signAndSendTransaction",
                "caip2": _get_solana_caip2(),
                "params": {
                    "transaction": tx_base64,
                    "encoding": "base64",
                },
            },
        )

    if response.status_code not in (200, 201):
        body = response.text
        # Log the full body server-side so operators have the context.
        logger.error(
            "Privy sign-and-send failed for wallet %s: status=%s body=%s",
            wallet_id, response.status_code, body,
        )
        # Audit fix: do NOT include the raw Privy body in the exception
        # message — it propagates to the frontend via the route's error
        # response and could leak Privy-internal IDs, partial wallet
        # info, or auth-related details. Generic message + status only.
        raise Exception(
            f"Withdrawal signing failed (HTTP {response.status_code})"
        )

    data: dict[str, Any] = response.json()
    # Privy returns { hash: "<tx_signature>" } or { data: { hash: "..." } }
    tx_hash = data.get("hash") or data.get("data", {}).get("hash", "")
    if not tx_hash:
        raise Exception(f"Privy sign-and-send returned no transaction hash: {data}")
    return tx_hash


async def execute_withdrawal(
    agent_wallet_privy_id: str,
    agent_wallet_address: str,
    master_wallet_address: str,
    amount: float,
    mint_address: str,
    decimals: int = 6,
) -> str:
    """
    Send SPL tokens from a user's agentWallet back to their masterWallet.
    The agentWallet is a Privy server wallet — signing happens via Privy API.

    Returns Solana transaction signature.
    """
    agent = Pubkey.from_string(agent_wallet_address)
    master = Pubkey.from_string(master_wallet_address)
    mint = Pubkey.from_string(mint_address)
    raw_amount = round(amount * (10 ** decimals))

    agent_ata = get_ata(agent, mint)
    master_ata = get_ata(master, mint)

    async with AsyncClient(_get_rpc_url(), timeout=RPC_TIMEOUT_SECONDS) as client:
        resp = await client.get_latest_blockhash(commitment="finalized")
        blockhash = resp.value.blockhash

    # Build instructions
    create_ata_ix = _create_ata_idempotent_ix(agent, master_ata, master, mint)
    transfer_ix = _transfer_checked_ix(agent_ata, mint, master_ata, agent, raw_amount, decimals)

    # Agent wallet is fee payer — Privy will sign
    msg = Message.new_with_blockhash(
        [create_ata_ix, transfer_ix],
        agent,
        blockhash,
    )
    tx = Transaction.new_unsigned(msg)

    tx_bytes = bytes(tx)
    tx_base64 = base64.b64encode(tx_bytes).decode("ascii")

    return await _sign_and_send_solana_transaction(agent_wallet_privy_id, tx_base64)
