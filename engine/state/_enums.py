"""Persistent-state enums. Pure data — no logic, no I/O."""

from __future__ import annotations

from enum import Enum

__all__ = ["PositionStatus", "AccountMarginState", "OptionsOrderStatus"]


class PositionStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    LIQUIDATED = "liquidated"


class AccountMarginState(str, Enum):
    NORMAL = "normal"
    CLOSE_ONLY = "close_only"
    PARTIAL_LIQUIDATION = "partial_liquidation"
    FULL_LIQUIDATION_PENDING = "full_liquidation_pending"
    LIQUIDATED = "liquidated"


class OptionsOrderStatus(str, Enum):
    CREATED = "created"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    REJECTED = "rejected"
