"""Collateral routes — on-chain deposit/withdraw + balance queries.

Port of backend/src/routes/collateral.ts.

Each user has a Privy server-managed agentWallet. USDP flows:
  Deposit:   masterWallet (Phantom) -> agentWallet ATA  [user signs]
  Withdraw:  agentWallet ATA -> masterWallet             [Privy signs]

Endpoints:
  POST /collateral/deposit/prepare  -> { tx_base64 }  (unsigned SPL tx for Phantom)
  POST /collateral/deposit/verify   -> { deposited, cashBalance, equity }
  POST /collateral/withdraw         -> agent signs on-chain, deducts DB
  GET  /collateral/agent-wallet     -> agent wallet info
  POST /collateral/agent-wallet/fund-sol -> (deprecated) airdrop endpoint
  GET  /collateral/balance/:user    -> account state
"""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

import engine.state as state
from api.auth import AuthError, require_authorized_user
from db.models import UserWalletMapping
from db.session import get_session_factory

logger = logging.getLogger(__name__)

router = APIRouter()

# Idempotency for deposit verification is now DB-backed via
# state.credit_verified_deposit_atomic + the ProcessedDeposit table.
# The previous in-memory `_processed_tx_signatures` set was vulnerable
# to process restarts (set wiped → tx claimable twice) and multi-worker
# drift (separate sets per worker).


# ── Agent wallet resolution ──


async def _resolve_agent_wallet_info(user: str) -> dict[str, Any]:
    """Resolve agentWallet info for a canonical user string.

    Accepts either the agentWallet Solana address or the privyUserId.
    Raises if no mapping is found.
    """
    factory = get_session_factory()
    async with factory() as session:
        # Primary: user IS the agentWallet address
        result = await session.execute(
            select(UserWalletMapping).where(UserWalletMapping.agent_wallet == user)
        )
        by_agent = result.scalar_one_or_none()
        if by_agent:
            return {
                "agent_wallet": by_agent.agent_wallet,
                "agent_wallet_privy_id": by_agent.agent_wallet_privy_id,
                "master_wallet": by_agent.master_wallet,
            }

        # Secondary: user is the privyUserId
        result = await session.execute(
            select(UserWalletMapping).where(UserWalletMapping.privy_user_id == user)
        )
        by_privy = result.scalar_one_or_none()
        if by_privy:
            return {
                "agent_wallet": by_privy.agent_wallet,
                "agent_wallet_privy_id": by_privy.agent_wallet_privy_id,
                "master_wallet": by_privy.master_wallet,
            }

    # Not found
    raise _WalletNotRegisteredError(
        "Agent wallet not registered — connect your wallet and wait for setup to complete"
    )


class _WalletNotRegisteredError(Exception):
    code = "wallet_not_registered"
    status_code = 400


# ── Request bodies ──


class DepositPrepareBody(BaseModel):
    user: str
    wallet_address: str | None = None
    amount: float = Field(gt=0, le=10_000_000)
    mint: str | None = None
    decimals: int | None = Field(default=None, ge=0, le=18)


class DepositVerifyBody(BaseModel):
    user: str
    tx_signature: str = Field(min_length=1)


class WithdrawBody(BaseModel):
    user: str
    amount: float = Field(gt=0)
    destination_wallet: str | None = None
    mint: str | None = None
    decimals: int | None = Field(default=None, ge=0, le=18)


class FundSolBody(BaseModel):
    user: str


# ── Deposit: prepare unsigned transaction ──


@router.post("/collateral/deposit/prepare")
async def deposit_prepare(request: Request, body: DepositPrepareBody) -> Any:
    """Build an unsigned SPL transfer tx for the user's Phantom wallet to sign."""
    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    try:
        usdp_mint = os.environ.get("USDP_MINT", "")
        mint = body.mint or usdp_mint
        if not mint:
            return JSONResponse(
                status_code=400,
                content={"code": "missing_mint", "message": "mint is required (or configure USDP_MINT)"},
            )

        wallet_info = await _resolve_agent_wallet_info(user)
        master_wallet = body.wallet_address or wallet_info["master_wallet"] or user
        agent_wallet_address = wallet_info["agent_wallet"]

        # Lazy import — vault module may not exist in all environments
        from exchange.vault import build_deposit_transaction  # type: ignore[import-untyped]
        tx_base64 = await build_deposit_transaction(
            master_wallet,
            body.amount,
            mint,
            agent_wallet_address,
            body.decimals or 6,
        )

        return {
            "user": user,
            "wallet_address": master_wallet,
            "agent_wallet": agent_wallet_address,
            "amount": body.amount,
            "mint": mint,
            "tx_base64": tx_base64,
        }
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except _WalletNotRegisteredError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except ModuleNotFoundError:
        return JSONResponse(
            status_code=503,
            content={
                "code": "vault_unavailable",
                "message": "Collateral vault integration is not available in this backend runtime",
            },
        )
    except Exception as e:
        logger.error("Deposit prepare failed: %s", e)
        return JSONResponse(status_code=500, content={"code": "prepare_failed", "message": "Deposit preparation failed"})


# ── Deposit: verify on-chain and credit DB ──


@router.post("/collateral/deposit/verify")
async def deposit_verify(request: Request, body: DepositVerifyBody) -> Any:
    """Verify an on-chain deposit tx and credit the user's account."""
    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    try:
        wallet_info = await _resolve_agent_wallet_info(user)

        from exchange.vault import verify_deposit_transaction  # type: ignore[import-untyped]
        deposit_info = await verify_deposit_transaction(
            body.tx_signature,
            wallet_info["agent_wallet"],
        )

        # Third-party deposit policy (deliberate): a transfer to your own
        # agent ATA gets credited regardless of which wallet sent it. The
        # auth-gated verify endpoint already restricts claims to the user
        # who owns the destination ATA; the sender ≠ master_wallet case
        # is a voluntary on-chain transfer to your custody (gift, fee-
        # paying friend, multisig leg). Confused-user mispastes are the
        # sender's responsibility, not the system's. We log at INFO when
        # sender differs so the audit trail captures the source wallet.
        if (
            wallet_info["master_wallet"]
            and deposit_info["sender"].lower() != wallet_info["master_wallet"].lower()
        ):
            logger.info(
                "Third-party deposit credited for user %s: sender=%s (registered master=%s)",
                user, deposit_info["sender"], wallet_info["master_wallet"],
            )

        # Atomic credit + idempotency record + event log (audit fix:
        # replaces the prior in-memory `_processed_tx_signatures` check
        # which lost state on restart and across workers).
        newly_processed = await state.credit_verified_deposit_atomic(
            tx_signature=body.tx_signature,
            user=user,
            amount=deposit_info["amount"],
            mint=deposit_info.get("mint", ""),
            sender=deposit_info.get("sender"),
        )

        account = await state.get_account(user)
        equity = await state.account_equity(user)

        if not newly_processed:
            return {
                "user": user,
                "already_processed": True,
                "cashBalance": round(account.cash_balance if account else 0, 6),
                "equity": round(equity, 6),
            }

        logger.info(
            "On-chain deposit verified and credited: user=%s amount=%s mint=%s tx=%s",
            user, deposit_info["amount"], deposit_info.get("mint"), body.tx_signature,
        )

        return {
            "user": user,
            "deposited": deposit_info["amount"],
            "mint": deposit_info.get("mint"),
            "tx_signature": body.tx_signature,
            "cashBalance": round(account.cash_balance if account else 0, 6),
            "equity": round(equity, 6),
        }
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except _WalletNotRegisteredError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except ModuleNotFoundError:
        return JSONResponse(
            status_code=503,
            content={
                "code": "vault_unavailable",
                "message": "Collateral vault integration is not available in this backend runtime",
            },
        )
    except Exception as e:
        msg = str(e)
        logger.error("Deposit verify failed: %s", msg)
        return JSONResponse(status_code=400, content={"code": "verify_failed", "message": "Deposit verification failed"})


# ── Withdraw: Privy signs agentWallet -> masterWallet, then deducts DB ──


@router.post("/collateral/withdraw")
async def withdraw(request: Request, body: WithdrawBody) -> Any:
    """Execute an on-chain withdrawal via agent wallet, then deduct DB."""
    comp = request.app.state.components

    try:
        user = (await require_authorized_user(request, body.user)) or body.user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})

    try:
        # Refresh risk state before checking withdrawable
        spot_prices = comp.get_spot_prices()
        if spot_prices:
            await comp.risk_engine.refresh_account_state(user, spot_prices)

        withdrawable = await state.get_withdrawable(user)
        if body.amount > withdrawable:
            return JSONResponse(
                status_code=400,
                content={
                    "code": "insufficient_withdrawable",
                    "message": f"Withdrawable: {withdrawable:.6f}, requested: {body.amount}",
                },
            )

        usdp_mint = os.environ.get("USDP_MINT", "")
        mint = body.mint or usdp_mint
        if not mint:
            return JSONResponse(
                status_code=400,
                content={"code": "missing_mint", "message": "mint is required (or configure USDP_MINT)"},
            )

        wallet_info = await _resolve_agent_wallet_info(user)
        destination = body.destination_wallet or wallet_info["master_wallet"] or user

        if not wallet_info.get("agent_wallet_privy_id"):
            return JSONResponse(
                status_code=503,
                content={
                    "code": "agent_wallet_not_configured",
                    "message": "Agent wallet Privy ID not found — re-register to create a server wallet",
                },
            )

        from exchange.vault import execute_withdrawal  # type: ignore[import-untyped]
        # Note: an under-funded agent wallet (insufficient SOL for fees)
        # surfaces naturally as an on-chain tx failure → Privy returns
        # an error → we raise. A pre-flight check would add an extra RPC
        # round-trip on every withdrawal just to log a warning, so we
        # rely on the natural failure path. Out-of-band balance
        # monitoring is the right place for SOL-low alerts.
        tx_signature = await execute_withdrawal(
            wallet_info["agent_wallet_privy_id"],
            wallet_info["agent_wallet"],
            destination,
            body.amount,
            mint,
            body.decimals or 6,
        )

        await state.withdraw(user, body.amount)

        equity = await state.account_equity(user)
        new_withdrawable = await state.get_withdrawable(user)
        account = await state.get_account(user)

        logger.info(
            "On-chain withdrawal executed: user=%s amount=%s destination=%s mint=%s tx=%s",
            user, body.amount, destination, mint, tx_signature,
        )

        return {
            "user": user,
            "withdrawn": body.amount,
            "destination": destination,
            "mint": mint,
            "tx_signature": tx_signature,
            "cashBalance": round(account.cash_balance if account else 0, 6),
            "equity": round(equity, 6),
            "withdrawable": round(new_withdrawable, 6),
        }
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except _WalletNotRegisteredError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except ModuleNotFoundError:
        return JSONResponse(
            status_code=503,
            content={
                "code": "vault_unavailable",
                "message": "Collateral vault integration is not available in this backend runtime",
            },
        )
    except Exception as e:
        msg = str(e) if str(e) else "Unknown error"
        logger.error("Withdrawal failed: %s", msg)
        return JSONResponse(status_code=400, content={"code": "withdrawal_failed", "message": msg})


# ── Agent wallet info ──


@router.get("/collateral/agent-wallet")
async def agent_wallet_info(request: Request, user: str = "") -> Any:
    """Get agent wallet address and on-chain SOL balance."""
    if not user or not user.strip():
        return JSONResponse(
            status_code=400,
            content={"code": "missing_user", "message": "user query param required"},
        )

    try:
        wallet_info = await _resolve_agent_wallet_info(user.strip())

        from solana.rpc.async_api import AsyncClient  # type: ignore[import-untyped]
        from solders.pubkey import Pubkey  # type: ignore[import-untyped]

        rpc_url = os.environ.get("SOLANA_RPC_URL", "https://api.devnet.solana.com")
        async with AsyncClient(rpc_url) as client:
            resp = await client.get_balance(Pubkey.from_string(wallet_info["agent_wallet"]))
            sol_lamports = resp.value if hasattr(resp, "value") else 0
            sol_balance = sol_lamports / 1e9

        return {
            "agent_wallet": wallet_info["agent_wallet"],
            "master_wallet": wallet_info["master_wallet"],
            "sol_balance": sol_balance,
            "sol_funded": sol_balance >= 0.005,
        }
    except _WalletNotRegisteredError as e:
        return JSONResponse(status_code=400, content={"code": "wallet_not_registered", "message": str(e)})
    except Exception as e:
        logger.error("Internal error: %s", e)
        return JSONResponse(status_code=500, content={"code": "internal_error", "message": "Internal server error"})


# ── Agent wallet SOL funding helper (deprecated) ──


@router.post("/collateral/agent-wallet/fund-sol")
async def fund_sol(request: Request, body: FundSolBody) -> Any:
    """Deprecated — automatic faucet funding removed."""
    try:
        wallet_info = await _resolve_agent_wallet_info(body.user)
        return JSONResponse(
            status_code=410,
            content={
                "code": "airdrop_removed",
                "message": "Automatic faucet funding has been removed. Fund the agent wallet from the user's EOA.",
                "agent_wallet": wallet_info["agent_wallet"],
            },
        )
    except _WalletNotRegisteredError as e:
        return JSONResponse(status_code=400, content={"code": "wallet_not_registered", "message": str(e)})
    except Exception as e:
        msg = str(e)
        logger.error("Agent wallet SOL funding helper failed: %s", msg)
        return JSONResponse(status_code=500, content={"code": "funding_helper_failed", "message": "SOL funding failed"})


# ── Balance query ──


@router.get("/collateral/balance/{user}")
async def balance(request: Request, user: str) -> Any:
    """Query account balance, equity, and withdrawable amount."""
    try:
        authorized_user = (await require_authorized_user(request, user)) or user
    except AuthError as e:
        return JSONResponse(status_code=e.status_code, content={"code": e.code, "message": str(e)})
    except Exception as e:
        logger.error("Internal error: %s", e)
        return JSONResponse(status_code=500, content={"code": "internal_error", "message": "Internal server error"})

    account = await state.get_account_if_exists(authorized_user)
    if not account:
        return {
            "user": authorized_user,
            "exists": False,
            "cashBalance": 0,
            "equity": 0,
            "withdrawable": 0,
        }

    equity = await state.account_equity(authorized_user)
    margin_locked = await state.total_margin_locked(authorized_user)
    withdrawable = await state.get_withdrawable(authorized_user)

    return {
        "user": authorized_user,
        "exists": True,
        "cashBalance": round(account.cash_balance, 6),
        "equity": round(equity, 6),
        "marginLocked": round(margin_locked, 6),
        "withdrawable": round(withdrawable, 6),
        "marginState": account.margin_state,
    }
