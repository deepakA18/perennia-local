"""
Pacifica exchange types.

Dataclasses for all API responses. Strict typing, from_dict factories.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class OrderSide(str, Enum):
    BID = "bid"
    ASK = "ask"
    # Pacifica trade history returns these extended side values
    OPEN_LONG = "open_long"
    OPEN_SHORT = "open_short"
    CLOSE_LONG = "close_long"
    CLOSE_SHORT = "close_short"


class OrderTIF(str, Enum):
    GTC = "GTC"
    IOC = "IOC"
    ALO = "ALO"   # post-only (add liquidity only)
    TOB = "TOB"   # top of book


class PositionSide(str, Enum):
    LONG = "long"
    SHORT = "short"
    BID = "bid"    # Pacifica sometimes returns bid/ask instead of long/short
    ASK = "ask"


class MarginMode(str, Enum):
    CROSS = "cross"
    ISOLATED = "isolated"


@dataclass(frozen=True, slots=True)
class PacificaOrder:
    order_id: int
    symbol: str
    side: OrderSide
    price: str | None
    amount: str
    filled: str
    status: str
    tif: OrderTIF | None = None
    client_order_id: str | None = None
    builder_code: str | None = None
    reduce_only: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PacificaOrder:
        return cls(
            order_id=d.get("order_id", 0),
            symbol=d.get("symbol", ""),
            side=OrderSide(d["side"]) if "side" in d else OrderSide.BID,
            price=d.get("price"),
            amount=str(d.get("amount", "0")),
            filled=str(d.get("filled", "0")),
            status=d.get("status", ""),
            tif=OrderTIF(d["tif"]) if "tif" in d else None,
            client_order_id=d.get("client_order_id"),
            builder_code=d.get("builder_code"),
            reduce_only=d.get("reduce_only", False),
        )


@dataclass(frozen=True, slots=True)
class PacificaPosition:
    symbol: str
    side: PositionSide
    size: str
    entry_price: str
    mark_price: str
    unrealized_pnl: str
    margin: str
    leverage: str
    liquidation_price: str | None = None
    funding: str = "0"
    isolated: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PacificaPosition:
        # Pacifica uses "amount" not "size" for position quantity
        size = str(d.get("amount", d.get("size", "0")))
        return cls(
            symbol=d.get("symbol", ""),
            side=PositionSide(d["side"]) if "side" in d else PositionSide.LONG,
            size=size,
            entry_price=str(d.get("entry_price", "0")),
            mark_price=str(d.get("mark_price", "0")),
            unrealized_pnl=str(d.get("unrealized_pnl", "0")),
            margin=str(d.get("margin", "0")),
            leverage=str(d.get("leverage", "1")),
            liquidation_price=str(d.get("liquidation_price", "")) or None,
            funding=str(d.get("funding", "0")),
            isolated=d.get("isolated", False),
        )


@dataclass(frozen=True, slots=True)
class PacificaFill:
    trade_id: int
    order_id: int
    symbol: str
    side: OrderSide
    price: str
    amount: str
    fee: str
    timestamp: int
    builder_code: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PacificaFill:
        return cls(
            trade_id=d.get("trade_id", 0),
            order_id=d.get("order_id", 0),
            symbol=d.get("symbol", ""),
            side=OrderSide(d["side"]) if "side" in d else OrderSide.BID,
            price=str(d.get("price", "0")),
            amount=str(d.get("amount", "0")),
            fee=str(d.get("fee", "0")),
            timestamp=d.get("timestamp", 0),
            builder_code=d.get("builder_code"),
        )


@dataclass(frozen=True, slots=True)
class PacificaFundingRate:
    symbol: str
    rate: str
    timestamp: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PacificaFundingRate:
        return cls(
            symbol=d.get("symbol", ""),
            rate=str(d.get("rate", "0")),
            timestamp=d.get("timestamp", 0),
        )


@dataclass(frozen=True, slots=True)
class AccountInfo:
    balance: str
    equity: str
    available_margin: str
    used_margin: str
    unrealized_pnl: str
    fee_level: int = 0
    maker_fee: str = "0"
    taker_fee: str = "0"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AccountInfo:
        return cls(
            balance=str(d.get("balance", "0")),
            equity=str(d.get("account_equity", d.get("equity", "0"))),
            available_margin=str(d.get("available_to_spend", d.get("available_margin", "0"))),
            used_margin=str(d.get("total_margin_used", d.get("used_margin", "0"))),
            unrealized_pnl=str(d.get("unrealized_pnl", "0")),
            fee_level=d.get("fee_level", 0),
            maker_fee=str(d.get("maker_fee", "0")),
            taker_fee=str(d.get("taker_fee", "0")),
        )


@dataclass(frozen=True, slots=True)
class OrderbookLevel:
    price: float
    size: float


@dataclass(frozen=True, slots=True)
class OrderbookSnapshot:
    symbol: str
    bids: tuple[OrderbookLevel, ...]
    asks: tuple[OrderbookLevel, ...]
    timestamp: int

    @property
    def mid_price(self) -> float | None:
        if self.bids and self.asks:
            return (self.bids[0].price + self.asks[0].price) / 2.0
        return None

    @property
    def spread(self) -> float | None:
        if self.bids and self.asks:
            return self.asks[0].price - self.bids[0].price
        return None

    @classmethod
    def from_dict(cls, d: dict[str, Any], symbol: str = "") -> OrderbookSnapshot:
        """Parse orderbook from Pacifica's format: {s, l: [bids, asks]}.

        Each level is {"p": price_str, "a": amount_str, "n": count}.
        Falls back to legacy [price, size] array format.
        """
        sym = d.get("s", symbol)

        # Pacifica format: "l" = [bids_list, asks_list]
        levels = d.get("l")
        if levels and isinstance(levels, list) and len(levels) >= 2:
            bids = tuple(
                OrderbookLevel(price=float(b["p"]), size=float(b["a"]))
                for b in levels[0] if isinstance(b, dict)
            )
            asks = tuple(
                OrderbookLevel(price=float(a["p"]), size=float(a["a"]))
                for a in levels[1] if isinstance(a, dict)
            )
        else:
            # Legacy fallback: {"bids": [[price, size], ...], "asks": ...}
            bids = tuple(
                OrderbookLevel(price=float(b[0]), size=float(b[1]))
                for b in d.get("bids", [])
            )
            asks = tuple(
                OrderbookLevel(price=float(a[0]), size=float(a[1]))
                for a in d.get("asks", [])
            )

        return cls(symbol=sym, bids=bids, asks=asks, timestamp=d.get("timestamp", 0))


@dataclass(frozen=True, slots=True)
class BuilderCodeApproval:
    builder_code: str
    max_fee_rate: str
    description: str
    updated_at: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BuilderCodeApproval:
        return cls(
            builder_code=d.get("builder_code", ""),
            max_fee_rate=str(d.get("max_fee_rate", "0")),
            description=d.get("description", ""),
            updated_at=d.get("updated_at", 0),
        )


# ── TWAP orders ──


@dataclass(frozen=True, slots=True)
class PacificaTwapOrder:
    order_id: int
    symbol: str
    side: OrderSide
    amount: str
    filled: str
    slippage_percent: str
    duration_in_seconds: int
    status: str
    client_order_id: str | None = None
    created_at: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> PacificaTwapOrder:
        return cls(
            order_id=d.get("order_id", 0),
            symbol=d.get("symbol", ""),
            side=OrderSide(d["side"]) if "side" in d else OrderSide.BID,
            amount=str(d.get("amount", "0")),
            filled=str(d.get("filled", "0")),
            slippage_percent=str(d.get("slippage_percent", "0.5")),
            duration_in_seconds=d.get("duration_in_seconds", 0),
            status=d.get("status", ""),
            client_order_id=d.get("client_order_id"),
            created_at=d.get("created_at", 0),
        )


# ── agent wallet ──


@dataclass(frozen=True, slots=True)
class AgentWallet:
    agent_wallet: str  # base58 public key
    created_at: int = 0

    @classmethod
    def from_dict(cls, d: Any) -> AgentWallet:
        # API may return a plain string (pubkey) or a dict
        if isinstance(d, str):
            return cls(agent_wallet=d)
        return cls(
            agent_wallet=d.get("agent_wallet", d.get("address", "")),
            created_at=d.get("created_at", 0),
        )


# ── batch orders ──


class BatchActionType(str, Enum):
    CREATE = "Create"
    CANCEL = "Cancel"


@dataclass(frozen=True, slots=True)
class BatchAction:
    """A single action within a batch order request."""
    action_type: BatchActionType
    data: dict[str, Any]  # signed payload for this action
