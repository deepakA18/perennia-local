"""
Auth routes — wallet registration and identity resolution.

Port of backend/src/routes/auth.ts.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

import engine.state as state
from api.auth import (
    AuthError,
    authenticate_request,
    create_privy_server_wallet,
    is_auth_enabled,
    resolve_agent_wallet,
)
from db.models import UserWalletMapping
from db.session import get_session_factory

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


class RegisterBody(BaseModel):
    master_wallet: str


class BootstrapBody(BaseModel):
    wallet_address: str | None = None


@router.post("/register")
async def register(request: Request, body: RegisterBody) -> dict[str, Any]:
    """
    POST /auth/register
    Links privyUserId -> masterWallet. Creates agent wallet if needed.
    Idempotent: subsequent calls return existing mapping.
    """
    identity = await authenticate_request(request)
    if is_auth_enabled() and not identity:
        raise AuthError("Missing Bearer token", "unauthorized", 401)

    privy_user_id = identity.user_id if identity else body.master_wallet
    master_wallet = body.master_wallet

    factory = get_session_factory()
    async with factory() as session:
        # Check for existing mapping
        result = await session.execute(
            select(UserWalletMapping).where(UserWalletMapping.privy_user_id == privy_user_id)
        )
        existing = result.scalar_one_or_none()

        if existing:
            agent_wallet_address = existing.agent_wallet
            agent_wallet_privy_id = existing.agent_wallet_privy_id
        else:
            agent_wallet_address = master_wallet
            agent_wallet_privy_id = None

            if is_auth_enabled():
                try:
                    agent_wallet_privy_id, agent_wallet_address = await create_privy_server_wallet()
                except Exception as exc:
                    logger.error("Privy wallet creation failed for %s: %s", master_wallet, exc)
                    # Fall back to master wallet so registration still succeeds
                    agent_wallet_address = master_wallet
                    agent_wallet_privy_id = None

            mapping = UserWalletMapping(
                privy_user_id=privy_user_id,
                master_wallet=master_wallet,
                agent_wallet=agent_wallet_address,
                agent_wallet_privy_id=agent_wallet_privy_id,
            )
            session.add(mapping)
            await session.commit()

    # Ensure account exists
    await state.ensure_account(agent_wallet_address)
    account = await state.get_account(agent_wallet_address)

    return {
        "privy_user_id": privy_user_id,
        "master_wallet": master_wallet,
        "agent_wallet": agent_wallet_address,
        "agent_wallet_privy_id": agent_wallet_privy_id,
        "account": {
            "cash_balance": round(account.cash_balance, 6) if account else 0,
            "margin_state": account.margin_state if account else "normal",
        } if account else None,
    }


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    """GET /auth/me — returns authenticated identity and resolved wallet."""
    identity = await authenticate_request(request)
    if not identity:
        return {
            "authenticated": False,
            "auth_enabled": is_auth_enabled(),
            "privy_user_id": None,
            "master_wallet": None,
            "agent_wallet": None,
        }

    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(UserWalletMapping).where(UserWalletMapping.privy_user_id == identity.user_id)
        )
        mapping = result.scalar_one_or_none()

    agent_wallet = mapping.agent_wallet if mapping else None
    if agent_wallet:
        await state.ensure_account(agent_wallet)
    account = await state.get_account(agent_wallet) if agent_wallet else None

    return {
        "authenticated": True,
        "auth_enabled": is_auth_enabled(),
        "privy_user_id": identity.user_id,
        "master_wallet": mapping.master_wallet if mapping else None,
        "agent_wallet": agent_wallet,
        "account": {
            "cash_balance": round(account.cash_balance, 6),
            "margin_state": account.margin_state,
        } if account else None,
    }


@router.post("/bootstrap")
async def bootstrap(request: Request, body: BootstrapBody) -> dict[str, Any]:
    """POST /auth/bootstrap — legacy endpoint for backwards compatibility."""
    identity = await authenticate_request(request)
    if is_auth_enabled() and not identity:
        raise AuthError("Missing Bearer token", "unauthorized", 401)

    privy_user_id = identity.user_id if identity else body.wallet_address
    if not privy_user_id:
        raise AuthError("Unable to determine authenticated user", "missing_user", 400)

    agent_wallet = await resolve_agent_wallet(privy_user_id) if identity else None
    canonical_user = agent_wallet or privy_user_id

    await state.ensure_account(canonical_user)
    account = await state.get_account(canonical_user)

    return {
        "authenticated": identity is not None,
        "auth_enabled": is_auth_enabled(),
        "user_id": canonical_user,
        "wallet_address": body.wallet_address,
        "account": {
            "cash_balance": round(account.cash_balance, 6),
            "margin_state": account.margin_state,
        } if account else None,
    }
