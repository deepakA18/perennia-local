"""
SQLAlchemy 2.0 models — matches the Prisma schema exactly.

Table names are PascalCase, column names are camelCase (Prisma convention).
Python attributes use snake_case with explicit column name mapping.

Both Prisma (TS backend) and SQLAlchemy (Python backend) share the same
PostgreSQL database during the parallel migration period.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from db.helpers import generate_cuid


class Base(DeclarativeBase):
    pass


# ── Position lifecycle ──


class OptionPosition(Base):
    __tablename__ = "OptionPosition"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, nullable=False)
    asset: Mapped[str] = mapped_column(String, nullable=False, default="BTC")
    strike: Mapped[float] = mapped_column("strike", Float, nullable=False)
    option_type: Mapped[str] = mapped_column("optionType", String, nullable=False)
    is_long: Mapped[bool] = mapped_column("isLong", Boolean, nullable=False)
    size: Mapped[float] = mapped_column("size", Float, nullable=False)
    entry_mark: Mapped[float] = mapped_column("entryMark", Float, nullable=False)
    entry_spot: Mapped[float] = mapped_column("entrySpot", Float, nullable=False)
    entry_iv: Mapped[float] = mapped_column("entryIv", Float, nullable=False)
    current_mark: Mapped[float] = mapped_column("currentMark", Float, nullable=False)
    current_spot: Mapped[float] = mapped_column("currentSpot", Float, nullable=False)
    margin_locked: Mapped[float] = mapped_column("marginLocked", Float, nullable=False, default=0)
    accumulated_funding: Mapped[float] = mapped_column("accumulatedFunding", Float, nullable=False, default=0)
    last_funding_ts: Mapped[datetime] = mapped_column("lastFundingTs", DateTime, nullable=False, server_default=func.now())
    delta: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    gamma: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    theta: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    vega: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String, nullable=False, default="open")
    realized_pnl: Mapped[float] = mapped_column("realizedPnl", Float, nullable=False, default=0)
    opened_at: Mapped[datetime] = mapped_column("openedAt", DateTime, nullable=False, server_default=func.now())
    closed_at: Mapped[Optional[datetime]] = mapped_column("closedAt", DateTime, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    funding_events: Mapped[list["FundingEvent"]] = relationship(back_populates="position", lazy="selectin")

    __table_args__ = (
        Index("OptionPosition_user_status_idx", "user", "status"),
        Index("OptionPosition_asset_status_idx", "asset", "status"),
    )


# ── Hourly funding settlement records ──


class FundingEvent(Base):
    __tablename__ = "FundingEvent"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    position_id: Mapped[str] = mapped_column("positionId", String, ForeignKey("OptionPosition.id"), nullable=False)
    asset: Mapped[str] = mapped_column(String, nullable=False)
    strike: Mapped[float] = mapped_column("strike", Float, nullable=False)
    option_type: Mapped[str] = mapped_column("optionType", String, nullable=False)
    mark_twap: Mapped[float] = mapped_column("markTwap", Float, nullable=False)
    spot_at_settlement: Mapped[float] = mapped_column("spotAtSettlement", Float, nullable=False)
    payoff: Mapped[float] = mapped_column(Float, nullable=False)
    funding_rate: Mapped[float] = mapped_column("fundingRate", Float, nullable=False)
    payment: Mapped[float] = mapped_column(Float, nullable=False)
    settled_at: Mapped[datetime] = mapped_column("settledAt", DateTime, nullable=False, server_default=func.now())

    position: Mapped["OptionPosition"] = relationship(back_populates="funding_events")

    __table_args__ = (
        Index("FundingEvent_positionId_idx", "positionId"),
    )


# ── Resting option orders ──


class OptionsOrder(Base):
    __tablename__ = "OptionsOrder"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, nullable=False)
    asset: Mapped[str] = mapped_column(String, nullable=False, default="BTC")
    strike: Mapped[float] = mapped_column("strike", Float, nullable=False)
    option_type: Mapped[str] = mapped_column("optionType", String, nullable=False)
    is_long: Mapped[bool] = mapped_column("isLong", Boolean, nullable=False)
    size: Mapped[float] = mapped_column("size", Float, nullable=False)
    filled_size: Mapped[float] = mapped_column("filledSize", Float, nullable=False, default=0)
    limit_price: Mapped[Optional[float]] = mapped_column("limitPrice", Float, nullable=True)
    stop_price: Mapped[Optional[float]] = mapped_column("stopPrice", Float, nullable=True)
    order_type: Mapped[str] = mapped_column("orderType", String, nullable=False)
    duration: Mapped[str] = mapped_column(String, nullable=False, default="GTC")
    status: Mapped[str] = mapped_column(String, nullable=False, default="created")
    margin_reserved: Mapped[float] = mapped_column("marginReserved", Float, nullable=False, default=0)
    expires_at: Mapped[Optional[datetime]] = mapped_column("expiresAt", DateTime, nullable=True)
    triggered_at: Mapped[Optional[datetime]] = mapped_column("triggeredAt", DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column("lastError", String, nullable=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column("rejectionReason", String, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column("updatedAt", DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    fills: Mapped[list["OrderFill"]] = relationship(back_populates="order", lazy="selectin")

    __table_args__ = (
        Index("OptionsOrder_user_status_idx", "user", "status"),
        Index("OptionsOrder_asset_status_idx", "asset", "status"),
        Index("OptionsOrder_createdAt_idx", "createdAt"),
    )


# ── Order fills ──


class OrderFill(Base):
    __tablename__ = "OrderFill"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    order_id: Mapped[str] = mapped_column("orderId", String, ForeignKey("OptionsOrder.id"), nullable=False)
    position_id: Mapped[Optional[str]] = mapped_column("positionId", String, nullable=True)
    fill_size: Mapped[float] = mapped_column("fillSize", Float, nullable=False)
    fill_price: Mapped[float] = mapped_column("fillPrice", Float, nullable=False)
    hedge_cost: Mapped[float] = mapped_column("hedgeCost", Float, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())

    order: Mapped["OptionsOrder"] = relationship(back_populates="fills")

    __table_args__ = (
        Index("OrderFill_orderId_idx", "orderId"),
    )


# ── Hedge orders placed on Pacifica perps ──


class HedgeOrder(Base):
    __tablename__ = "HedgeOrder"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    position_id: Mapped[str] = mapped_column("positionId", String, nullable=False, default="")
    symbol: Mapped[str] = mapped_column(String, nullable=False)
    side: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    order_type: Mapped[str] = mapped_column("orderType", String, nullable=False, default="market")
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    pacifica_order_id: Mapped[Optional[str]] = mapped_column("pacificaOrderId", String, nullable=True)
    fill_price: Mapped[Optional[float]] = mapped_column("fillPrice", Float, nullable=True)
    fill_amount: Mapped[Optional[float]] = mapped_column("fillAmount", Float, nullable=True)
    slippage: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())


# ── Per-user account risk state ──


class AccountState(Base):
    __tablename__ = "AccountState"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    cash_balance: Mapped[float] = mapped_column("cashBalance", Float, nullable=False, default=0)
    equity: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    initial_margin_required: Mapped[float] = mapped_column("initialMarginRequired", Float, nullable=False, default=0)
    maintenance_margin_required: Mapped[float] = mapped_column("maintenanceMarginRequired", Float, nullable=False, default=0)
    liquidation_threshold: Mapped[float] = mapped_column("liquidationThreshold", Float, nullable=False, default=0)
    margin_state: Mapped[str] = mapped_column("marginState", String, nullable=False, default="normal")
    margin_call_at: Mapped[Optional[datetime]] = mapped_column("marginCallAt", DateTime, nullable=True)
    deficit: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    liquidation_in_progress: Mapped[bool] = mapped_column("liquidationInProgress", Boolean, nullable=False, default=False)
    pending_liquidation: Mapped[bool] = mapped_column("pendingLiquidation", Boolean, nullable=False, default=False)
    pending_liquidation_reason: Mapped[Optional[str]] = mapped_column("pendingLiquidationReason", String, nullable=True)
    last_event_at: Mapped[datetime] = mapped_column("lastEventAt", DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column("updatedAt", DateTime, nullable=False, server_default=func.now(), onupdate=func.now())
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


# ── Account events ──


class AccountEvent(Base):
    __tablename__ = "AccountEvent"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column("eventType", String, nullable=False)
    message: Mapped[str] = mapped_column(String, nullable=False, default="")
    amount: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())

    __table_args__ = (
        Index("AccountEvent_user_eventType_idx", "user", "eventType"),
    )


# ── Insurance fund draws ──


class InsuranceDraw(Base):
    __tablename__ = "InsuranceDraw"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False, default="liquidation_deficit")
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())


# ── Socialized loss events ──


class SocializedLossEvent(Base):
    __tablename__ = "SocializedLossEvent"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    user: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False, default="insurance_exhausted")
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())


# ── Insurance fund singleton ──


class InsuranceFund(Base):
    __tablename__ = "InsuranceFund"

    id: Mapped[str] = mapped_column(String, primary_key=True, default="singleton")
    balance: Mapped[float] = mapped_column(Float, nullable=False, default=100000)


# ── Wallet identity mapping ──


class UserWalletMapping(Base):
    __tablename__ = "UserWalletMapping"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=generate_cuid)
    privy_user_id: Mapped[str] = mapped_column("privyUserId", String, unique=True, nullable=False)
    master_wallet: Mapped[str] = mapped_column("masterWallet", String, unique=True, nullable=False)
    agent_wallet: Mapped[str] = mapped_column("agentWallet", String, unique=True, nullable=False)
    agent_wallet_privy_id: Mapped[Optional[str]] = mapped_column("agentWalletPrivyId", String, unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column("updatedAt", DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("UserWalletMapping_masterWallet_idx", "masterWallet"),
        Index("UserWalletMapping_agentWallet_idx", "agentWallet"),
    )


# ── Deposit idempotency ──


class ProcessedDeposit(Base):
    """Persistent record of an on-chain deposit tx that has been credited.

    Replaces an in-memory `_processed_tx_signatures` set that was vulnerable
    to:
      - process restart (set wiped → same tx claimable twice)
      - multi-worker drift (each worker had its own set)
      - non-atomic crash between credit and idempotency record

    `tx_signature` is the primary key — the unique constraint on insert
    is the idempotency mechanism. Tx signatures are deterministic per
    Solana transaction, so duplicate-claim attempts collide at the DB
    level inside the atomic credit transaction.
    """
    __tablename__ = "ProcessedDeposit"

    tx_signature: Mapped[str] = mapped_column("txSignature", String, primary_key=True)
    user: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    mint: Mapped[str] = mapped_column(String, nullable=False)
    sender: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        "createdAt", DateTime, nullable=False, server_default=func.now(),
    )

    __table_args__ = (
        Index("ProcessedDeposit_user_idx", "user"),
    )
