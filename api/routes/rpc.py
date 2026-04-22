"""Solana JSON-RPC proxy — keeps Helius API key server-side."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.lib.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter()

ALLOWED_METHODS = frozenset({
    "getBalance",
    "getTokenAccountsByOwner",
    "getLatestBlockhash",
    "getRecentBlockhash",
    "sendTransaction",
    "confirmTransaction",
    "getSignatureStatuses",
    "getBlockHeight",
})


class RpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str = 1
    method: str
    params: list[Any] = Field(default_factory=list)


async def forward_rpc(body: dict[str, Any], rpc_url: str) -> dict[str, Any]:
    """Forward a JSON-RPC request to the Solana RPC provider."""
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(rpc_url, json=body)
            resp.raise_for_status()
            return resp.json()
    except httpx.TimeoutException:
        logger.warning("Solana RPC timeout for method %s", body.get("method"))
        raise HTTPException(status_code=504, detail="RPC provider timed out")
    except httpx.HTTPStatusError as exc:
        logger.warning("Solana RPC upstream error: %s", exc.response.status_code)
        raise HTTPException(status_code=502, detail="RPC provider returned an error")
    except httpx.HTTPError as exc:
        logger.warning("Solana RPC transport error: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="RPC provider unreachable")


@router.post("/rpc")
async def rpc_proxy(req: RpcRequest) -> dict[str, Any]:
    """Proxy a Solana JSON-RPC call to the configured RPC provider."""
    if req.method not in ALLOWED_METHODS:
        raise HTTPException(status_code=400, detail=f"RPC method '{req.method}' is not allowed")

    settings = get_settings()
    body = req.model_dump()
    return await forward_rpc(body, settings.SOLANA_RPC_URL)
