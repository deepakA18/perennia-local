"""
On-chain USDC deposit to Pacifica via Solana transaction.

Ported from the official Pacifica Python SDK (rest/deposit.py).
Defaults to DEVNET for hackathon development.

Flow:
  1. Derive user's USDC ATA (Associated Token Account)
  2. Build Anchor "deposit" instruction with Borsh-encoded amount
  3. Submit Solana transaction signed by user keypair
  4. Pacifica credits the account off-chain after on-chain confirmation

NOTE: On-chain deposits are separate from the REST API.
      The REST API handles trading; this handles USDC custody.
"""

from __future__ import annotations

import hashlib
import logging

from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from exchange.constants import (
    ASSOCIATED_TOKEN_PROGRAM_ID_STR,
    CENTRAL_STATE,
    PACIFICA_VAULT,
    PROGRAM_ID,
    SOLANA_RPC_URL,
    SYSTEM_PROGRAM_ID,
    TOKEN_PROGRAM_ID_STR,
    USDC_MINT,
)

logger = logging.getLogger(__name__)

# Solana system pubkeys
_SYS_PROGRAM = Pubkey.from_string(SYSTEM_PROGRAM_ID)
_TOKEN_PROGRAM = Pubkey.from_string(TOKEN_PROGRAM_ID_STR)
_ASSOC_TOKEN_PROGRAM = Pubkey.from_string(ASSOCIATED_TOKEN_PROGRAM_ID_STR)


def _get_discriminator(name: str) -> bytes:
    """Anchor instruction discriminator: first 8 bytes of sha256("global:{name}")."""
    return hashlib.sha256(f"global:{name}".encode()).digest()[:8]


def _encode_u64(value: int) -> bytes:
    """Borsh-encode a u64 (little-endian 8 bytes). Avoids borsh_construct dependency."""
    return value.to_bytes(8, byteorder="little")


def get_associated_token_address(owner: Pubkey, mint: Pubkey) -> Pubkey:
    """Derive the ATA for an owner + mint using the standard PDA seeds."""
    return Pubkey.find_program_address(
        [bytes(owner), bytes(_TOKEN_PROGRAM), bytes(mint)],
        _ASSOC_TOKEN_PROGRAM,
    )[0]


def build_deposit_instruction(
    depositor: Pubkey,
    amount_usdc: float,
) -> Instruction:
    """
    Build the Pacifica "deposit" Anchor instruction.

    Args:
        depositor: user's Solana pubkey
        amount_usdc: amount in human-readable USDC (e.g. 100.0 = 100 USDC)

    Returns:
        Solana Instruction ready to add to a Transaction.
    """
    program_id = Pubkey.from_string(PROGRAM_ID)
    central_state = Pubkey.from_string(CENTRAL_STATE)
    vault = Pubkey.from_string(PACIFICA_VAULT)
    usdc_mint = Pubkey.from_string(USDC_MINT)

    # user's USDC ATA
    user_usdc_ata = get_associated_token_address(depositor, usdc_mint)

    # event authority PDA
    event_authority, _ = Pubkey.find_program_address(
        [b"__event_authority"], program_id
    )

    # account metas — exact order from Pacifica's Anchor IDL
    keys = [
        AccountMeta(pubkey=depositor, is_signer=True, is_writable=True),
        AccountMeta(pubkey=user_usdc_ata, is_signer=False, is_writable=True),
        AccountMeta(pubkey=central_state, is_signer=False, is_writable=True),
        AccountMeta(pubkey=vault, is_signer=False, is_writable=True),
        AccountMeta(pubkey=_TOKEN_PROGRAM, is_signer=False, is_writable=False),
        AccountMeta(pubkey=_ASSOC_TOKEN_PROGRAM, is_signer=False, is_writable=False),
        AccountMeta(pubkey=usdc_mint, is_signer=False, is_writable=False),
        AccountMeta(pubkey=_SYS_PROGRAM, is_signer=False, is_writable=False),
        AccountMeta(pubkey=event_authority, is_signer=False, is_writable=False),
        AccountMeta(pubkey=program_id, is_signer=False, is_writable=False),
    ]

    # instruction data: discriminator + borsh(u64 amount in 6-decimal lamports)
    amount_lamports = int(round(amount_usdc * 1_000_000))
    data = _get_discriminator("deposit") + _encode_u64(amount_lamports)

    return Instruction(program_id=program_id, accounts=keys, data=data)


async def deposit_usdc(
    keypair: Keypair,
    amount_usdc: float,
    rpc_url: str | None = None,
) -> str:
    """
    Deposit USDC into Pacifica (on-chain transaction).

    Args:
        keypair: user's Solana keypair (must have USDC in ATA)
        amount_usdc: amount to deposit (minimum 10 USDC on mainnet)
        rpc_url: Solana RPC URL (defaults to SOLANA_RPC_URL from constants)

    Returns:
        Transaction signature string.

    NOTE: Uses solana-py sync client internally. For production,
    consider using async RPC client.
    """
    from solana.rpc.api import Client
    from solana.transaction import Transaction

    url = rpc_url or SOLANA_RPC_URL
    client = Client(url)

    ix = build_deposit_instruction(keypair.pubkey(), amount_usdc)
    tx = Transaction().add(ix)

    logger.info(f"Depositing {amount_usdc} USDC to Pacifica via {url}")
    resp = client.send_transaction(tx, keypair)  # type: ignore[arg-type]

    sig = str(resp.value) if hasattr(resp, "value") else str(resp)
    logger.info(f"Deposit tx: {sig}")
    return sig
