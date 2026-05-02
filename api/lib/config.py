"""
Validated environment configuration.

Port of backend/src/lib/config.ts.
Uses Pydantic BaseSettings for type-safe env var parsing with defaults.
"""

from __future__ import annotations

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


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Call once at startup."""
    return Settings()
