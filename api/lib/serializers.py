"""
Response serializers — convert internal objects to API response format.

Port of backend/src/lib/serializers.ts.
Handles snake_case conversion and timestamp formatting.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

TAKER_FEE_RATE = 0.0005  # 5bps flat taker fee


def _ts(dt: datetime | None) -> float | None:
    """Convert datetime to Unix timestamp (seconds), or None."""
    return dt.timestamp() if dt else None


def serialize_quote(
    q: Any,
    open_interest: float | None = None,
    volume_24h: float | None = None,
) -> dict[str, Any]:
    """QuoteResult / OptionQuote -> frontend OptionQuote."""
    # Handle both flat Greeks (TS QuoteResult) and nested Greeks (Python OptionQuote)
    g = getattr(q, "greeks", None)
    delta = g.delta if g else getattr(q, "delta", 0)
    gamma = g.gamma if g else getattr(q, "gamma", 0)
    theta = g.theta if g else getattr(q, "theta", 0)
    vega = g.vega if g else getattr(q, "vega", 0)

    # option_type may be an enum — get its .value
    ot = q.option_type
    ot_str = ot.value if hasattr(ot, "value") else str(ot)

    return {
        "strike": q.strike,
        "option_type": ot_str,
        "bid": q.bid,
        "ask": q.ask,
        "mid": q.mid,
        "iv": q.iv,
        "bid_iv": getattr(q, "bid_iv", None),
        "ask_iv": getattr(q, "ask_iv", None),
        "bid_size": getattr(q, "bid_size", 0),
        "ask_size": getattr(q, "ask_size", 0),
        "greeks": {
            "delta": delta,
            "gamma": gamma,
            "theta": theta,
            "vega": vega,
        },
        "residual_risk_premium_bid": getattr(q, "bid_residual_premium", 0),
        "residual_risk_premium_ask": getattr(q, "ask_residual_premium", 0),
        "residual_gamma_premium_bid": getattr(q, "bid_gamma_premium", 0),
        "residual_gamma_premium_ask": getattr(q, "ask_gamma_premium", 0),
        "residual_vega_premium_bid": getattr(q, "bid_vega_premium", 0),
        "residual_vega_premium_ask": getattr(q, "ask_vega_premium", 0),
        "margin_required": getattr(q, "margin_required", 0),
        "funding_rate_hourly": getattr(q, "funding_rate_hourly", 0),
        "taker_fee_rate": TAKER_FEE_RATE,
        "open_interest": open_interest,
        "volume_24h": volume_24h,
    }


def serialize_position(pos: Any) -> dict[str, Any]:
    """OptionPosition -> frontend Position."""
    sign = 1.0 if pos.is_long else -1.0
    unrealized = sign * (pos.current_mark - pos.entry_mark) * pos.size
    net_pnl = unrealized - pos.accumulated_funding

    return {
        "id": pos.id,
        "user": pos.user,
        "asset": pos.asset,
        "strike": pos.strike,
        "option_type": pos.option_type,
        "is_long": pos.is_long,
        "size": pos.size,
        "entry_mark": pos.entry_mark,
        "current_mark": pos.current_mark,
        "current_spot": pos.current_spot,
        "margin_locked": pos.margin_locked,
        "accumulated_funding": pos.accumulated_funding,
        "unrealized_pnl": unrealized,
        "net_pnl": net_pnl,
        "status": pos.status,
        "delta": pos.delta,
        "gamma": pos.gamma,
        "theta": pos.theta,
        "vega": pos.vega,
        "opened_at": _ts(pos.opened_at),
    }


def serialize_position_detail(pos: Any, funding_history: list[Any]) -> dict[str, Any]:
    """OptionPosition + funding history -> frontend PositionDetail."""
    base = serialize_position(pos)
    base.update({
        "entry_spot": pos.entry_spot,
        "realized_pnl": pos.realized_pnl,
        "funding_history": [
            {
                "mark_twap": e.mark_twap,
                "payoff": e.payoff,
                "rate": e.funding_rate,
                "payment": e.payment,
                "settled_at": _ts(e.settled_at),
            }
            for e in funding_history
        ],
    })
    return base


def serialize_trade(t: Any) -> dict[str, Any]:
    """Closed position -> frontend Trade."""
    return {
        "id": t.id,
        "asset": t.asset,
        "strike": t.strike,
        "option_type": t.option_type,
        "is_long": t.is_long,
        "size": t.size,
        "entry_mark": t.entry_mark,
        "entry_spot": t.entry_spot,
        "realized_pnl": t.realized_pnl,
        "status": t.status,
        "opened_at": _ts(t.opened_at),
        "closed_at": _ts(t.closed_at),
    }


def serialize_order(o: Any) -> dict[str, Any]:
    """OptionsOrder -> frontend Order."""
    filled = getattr(o, "filled_size", 0) or 0
    size = getattr(o, "size", 0) or 0
    return {
        "id": o.id,
        "user": o.user,
        "asset": o.asset,
        "strike": o.strike,
        "option_type": o.option_type,
        "is_long": o.is_long,
        "size": size,
        "filled_size": filled,
        "remaining_size": max(0, size - filled),
        "limit_price": o.limit_price,
        "stop_price": o.stop_price,
        "order_type": o.order_type,
        "duration": o.duration,
        "status": o.status,
        "margin_reserved": o.margin_reserved,
        "expires_at": _ts(getattr(o, "expires_at", None)),
        "triggered_at": _ts(getattr(o, "triggered_at", None)),
        "created_at": _ts(getattr(o, "created_at", None)),
        "updated_at": _ts(getattr(o, "updated_at", None)),
        "last_error": getattr(o, "last_error", None),
        "rejection_reason": getattr(o, "rejection_reason", None),
        "fills": [
            {
                "id": f.id,
                "order_id": getattr(f, "order_id", None),
                "position_id": getattr(f, "position_id", None),
                "fill_size": f.fill_size,
                "fill_price": f.fill_price,
                "hedge_cost": getattr(f, "hedge_cost", 0),
                "created_at": _ts(getattr(f, "created_at", None)),
            }
            for f in (getattr(o, "fills", None) or [])
        ],
    }


def serialize_hedge_status(h: dict[str, Any]) -> dict[str, Any]:
    """Hedge status dict -> frontend HedgeStatus."""
    return {
        "symbol": h.get("symbol"),
        "target_delta": h.get("target_delta", 0),
        "net_gamma": h.get("net_gamma", 0),
        "current_hedge": h.get("current_hedge", 0),
        "deficit": h.get("deficit", 0),
        "is_balanced": h.get("is_balanced", True),
        "threshold": h.get("threshold", 0),
        "gamma_shock_delta": h.get("gamma_shock_delta", 0),
    }
