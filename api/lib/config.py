"""
Validated environment configuration.

Port of backend/src/lib/config.ts.
Uses Pydantic BaseSettings for type-safe env var parsing with defaults.
"""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings

# Sentinel: when BUILDER_CODE is left unset (default), resolve it from
# PACIFICA_API_URL.
#   - testnet: returns "" (empty) — Pacifica testnet has no registered
#     builder codes, so omitting the field from orders is the only way to
#     avoid 400 rejections. Override via BUILDER_CODE_TESTNET if Pacifica
#     ever registers a code on testnet for your account.
#   - mainnet: returns BUILDER_CODE_MAINNET (your registered mainnet code,
#     kept out of source).
# User can override either by setting BUILDER_CODE explicitly in env.
_BUILDER_CODE_AUTO = "<auto>"

# Funding-rate cap defaults, in basis points per hour, applied to strike.
# Capped both directions to prevent vol-surface poisoning from causing
# unbounded vault drain. Defaults differ by environment because the cap
# is one of several safety layers (vol halts, insurance fund, halt-aware
# order rejection); on testnet we keep the looser ceiling that exercises
# the funding mechanism aggressively, while mainnet uses a tighter
# ceiling so funding stays a mean-reversion nudge instead of a hidden
# liquidation engine. Explicit MAX_FUNDING_RATE_BPS_PER_HOUR overrides
# both. Sentinel -1.0 marks "use per-env default".
_FUNDING_CAP_BPS_AUTO = -1.0
_FUNDING_CAP_BPS_TESTNET = 50.0  # 0.5%/hr ≈ 12%/day — aggressive safety valve
_FUNDING_CAP_BPS_MAINNET = 15.0  # 0.15%/hr ≈ 3.6%/day — gentler steady-state


class Settings(BaseSettings):
    """All environment variables with defaults and validation."""

    # Server
    ENV: str = Field(default="development", validation_alias=AliasChoices("NODE_ENV", "ENV"))
    PORT: int = Field(default=8080)
    HOST: str = Field(default="0.0.0.0")
    LOG_LEVEL: str = Field(default="info")
    CORS_ALLOWED_ORIGINS: str = Field(default="*")
    RATE_LIMIT_WINDOW_MS: int = Field(default=60_000)
    RATE_LIMIT_MAX_REQUESTS: int = Field(default=240)

    # Pacifica REST / WS
    PACIFICA_API_URL: str = Field(default="https://test-api.pacifica.fi/api/v1")
    PACIFICA_WS_URL: str = Field(default="wss://test-ws.pacifica.fi/ws")

    # Pacifica signing
    PACIFICA_PRIVATE_KEY: str | None = Field(default=None)
    # BUILDER_CODE auto-resolves based on PACIFICA_API_URL:
    #   - testnet: BUILDER_CODE_TESTNET (default empty — Pacifica testnet has
    #     no registered codes, so omitting the field avoids 400 rejection).
    #   - mainnet: BUILDER_CODE_MAINNET (default empty).
    # Set BUILDER_CODE explicitly to override either.
    BUILDER_CODE: str = Field(default=_BUILDER_CODE_AUTO)
    # Per-network builder codes, kept out of source. Set in .env (gitignored).
    BUILDER_CODE_TESTNET: str = Field(default="")
    BUILDER_CODE_MAINNET: str = Field(default="")

    # Builder fee collection — 0.01% on every buy/sell
    BUILDER_FEE_ADDRESS: str | None = Field(default=None)
    BUILDER_FEE_RATE: str = Field(default="0.0001")

    # Solana RPC
    SOLANA_RPC_URL: str = Field(default="https://api.devnet.solana.com")

    # Collateral token
    USDP_MINT: str | None = Field(default=None)

    # Privy
    PRIVY_APP_ID: str | None = Field(default=None)
    PRIVY_APP_SECRET: str | None = Field(default=None)
    PRIVY_JWT_VERIFICATION_KEY: str | None = Field(default=None)

    # Invite gate (soft app-access barrier)
    INVITE_CODE: str = Field(default="0xoutsiders")
    INVITE_SIGNING_KEY: str | None = Field(default=None)
    INVITE_TOKEN_TTL_SEC: int = Field(default=7 * 86400)

    # Market data freshness
    MARKET_DATA_STALE_SEC: int = Field(default=60)
    QUOTE_TTL_SEC: int = Field(default=5)

    # Database
    DATABASE_URL: str = Field(default="postgresql://postgres:postgres@localhost:5433/perennia")
    DB_AUTO_CREATE: bool = Field(default=True)

    # Redis
    REDIS_URL: str = Field(default="redis://localhost:6379")

    # Pricing microservice (not needed in Python backend — direct function calls)
    PRICING_URL: str = Field(default="http://localhost:9000")

    # Funding-rate cap (basis points per hour, applied to strike). Resolved
    # per-env when left unset — see _FUNDING_CAP_BPS_* constants. Set
    # MAX_FUNDING_RATE_BPS_PER_HOUR explicitly to override.
    MAX_FUNDING_RATE_BPS_PER_HOUR: float = Field(default=_FUNDING_CAP_BPS_AUTO)

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    @field_validator("BUILDER_CODE", mode="after")
    @classmethod
    def _resolve_builder_code(cls, v: str, info) -> str:
        """When BUILDER_CODE is unset (sentinel), pick from PACIFICA_API_URL."""
        if v != _BUILDER_CODE_AUTO:
            return v
        api_url = info.data.get("PACIFICA_API_URL", "")
        is_testnet = "test-api" in api_url
        if is_testnet:
            return info.data.get("BUILDER_CODE_TESTNET", "") or ""
        return info.data.get("BUILDER_CODE_MAINNET", "") or ""

    @field_validator("MAX_FUNDING_RATE_BPS_PER_HOUR", mode="after")
    @classmethod
    def _resolve_funding_cap(cls, v: float, info) -> float:
        """Sentinel → per-env default; explicit value (any non-negative) wins."""
        if v >= 0:
            return v
        api_url = info.data.get("PACIFICA_API_URL", "")
        is_testnet = "test-api" in api_url
        return _FUNDING_CAP_BPS_TESTNET if is_testnet else _FUNDING_CAP_BPS_MAINNET


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Call once at startup.

    Side-effect: propagates the resolved funding-rate cap into os.environ so
    core/everlasting.py can read it without importing from api/. We only
    write when the env var is absent — preserving explicit overrides and
    test monkeypatches.
    """
    s = Settings()
    if "MAX_FUNDING_RATE_BPS_PER_HOUR" not in os.environ:
        os.environ["MAX_FUNDING_RATE_BPS_PER_HOUR"] = str(s.MAX_FUNDING_RATE_BPS_PER_HOUR)
    return s
