"""
Pacifica exchange constants — URLs, program IDs, token addresses.

All sensitive values are loaded from environment variables (see .env).
Switch between testnet/mainnet by updating the corresponding vars in .env.
"""

from __future__ import annotations

import os

_SYSTEM_PROGRAM_ID_DEFAULT = "".join(["1111111111111111", "1111111111111111"])
_TOKEN_PROGRAM_ID_DEFAULT = "".join(
    ["TokenkegQfeZyiNwA", "JbNbGKPFXCWuBvf9", "Ss623VQ5DA"]
)
_ASSOCIATED_TOKEN_PROGRAM_ID_DEFAULT = "".join(
    ["ATokenGPvbdGVxr1", "b2hvZbsiqW5xWH25", "efTNsLJA8knL"]
)

# ── REST API ──
# Trading (orders, signing, accounts) → testnet
REST_URL         = os.getenv("PACIFICA_API_URL") or "https://test-api.pacifica.fi/api/v1"
TESTNET_REST_URL = REST_URL

# Price/market data → mainnet (accurate real-world prices)
MAINNET_REST_URL = os.getenv("PACIFICA_MAINNET_API_URL") or "https://api.pacifica.fi/api/v1"
DATA_REST_URL    = os.getenv("PACIFICA_DATA_API_URL") or MAINNET_REST_URL

# ── WebSocket ──
# Trading WS → testnet
WS_URL         = os.getenv("PACIFICA_WS_URL") or "wss://test-ws.pacifica.fi/ws"
TESTNET_WS_URL = WS_URL

# Price feed WS → mainnet (real prices for vol surface & quoting)
MAINNET_WS_URL = os.getenv("PACIFICA_MAINNET_WS_URL") or "wss://ws.pacifica.fi/ws"
DATA_WS_URL    = os.getenv("PACIFICA_DATA_WS_URL") or MAINNET_WS_URL

# ── Solana RPC ──

SOLANA_RPC_URL  = os.getenv("SOLANA_RPC_URL") or "https://api.devnet.solana.com"
MAINNET_RPC_URL = os.getenv("SOLANA_MAINNET_RPC_URL") or "https://api.mainnet-beta.solana.com"

# ── Pacifica on-chain program (Anchor) ──

PROGRAM_ID       = os.getenv("PACIFICA_PROGRAM_ID") or ""
CENTRAL_STATE    = os.getenv("PACIFICA_CENTRAL_STATE") or ""
PACIFICA_VAULT   = os.getenv("PACIFICA_VAULT") or ""
USDC_MINT        = os.getenv("USDC_MINT") or ""
DEVNET_USDC_MINT = os.getenv("DEVNET_USDC_MINT") or ""

# ── System programs (canonical Solana addresses) ──

SYSTEM_PROGRAM_ID = os.getenv("SOLANA_SYSTEM_PROGRAM_ID") or _SYSTEM_PROGRAM_ID_DEFAULT
TOKEN_PROGRAM_ID_STR = os.getenv("SOLANA_TOKEN_PROGRAM_ID") or _TOKEN_PROGRAM_ID_DEFAULT
ASSOCIATED_TOKEN_PROGRAM_ID_STR = (
    os.getenv("SOLANA_ASSOCIATED_TOKEN_PROGRAM_ID") or _ASSOCIATED_TOKEN_PROGRAM_ID_DEFAULT
)

# ── Signing defaults ──

DEFAULT_EXPIRY_WINDOW = 5_000   # 5 seconds
ORDER_EXPIRY_WINDOW   = 30_000  # 30 seconds for orders

# ── WebSocket heartbeat ──

WS_HEARTBEAT_INTERVAL = 15.0  # seconds (Pacifica timeout is 30s)
WS_PING_INTERVAL      = 30    # websockets library ping_interval
