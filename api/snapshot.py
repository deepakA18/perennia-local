"""Canonical per-tick protocol snapshot — the WS broadcast's source of truth.

Previously the WS broadcast issued five DB queries *per connected user*
on every 1s tick: positions, orders, account, margin_locked,
order_margin. With N connected users that's 5N round trips per second.

This module collapses those to four bulk reads per tick (regardless of
N), computes per-user views in Python against the loaded data, and
publishes the result to:

  1. an in-process latest pointer (`current_snapshot()`) — used by the
     WS broadcast loop on the same process
  2. Redis under `perennia:snapshot:latest` — used by any other process
     (additional workers, scaled-out WS fan-out) when present

Redis is optional. If `init_redis()` couldn't connect, we still publish
the in-process pointer and the broadcast loop runs unchanged.

A fresh snapshot is built every `SNAPSHOT_INTERVAL_S` (default 1s).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

from api.lib.serializers import serialize_hedge_status, serialize_order, serialize_position
from db.redis_client import get_redis
from engine import state

logger = logging.getLogger(__name__)

SNAPSHOT_INTERVAL_S = float(os.environ.get("SNAPSHOT_INTERVAL_S", "1.0"))
SNAPSHOT_REDIS_KEY = "perennia:snapshot:latest"
# Snapshots live in Redis with a short TTL so a stalled writer doesn't
# leave stale data forever.
SNAPSHOT_REDIS_TTL_S = int(float(SNAPSHOT_INTERVAL_S) * 10) + 5


@dataclass
class UserView:
    positions: list[dict[str, Any]] = field(default_factory=list)
    orders: list[dict[str, Any]] = field(default_factory=list)
    portfolio_greeks: dict[str, Any] = field(default_factory=dict)
    balance: dict[str, Any] | None = None


@dataclass
class Snapshot:
    timestamp: float
    spot: dict[str, float]
    hedge: dict[str, Any]
    funding_countdown: int
    is_halted: bool
    halt_reasons: list[str]
    users: dict[str, UserView] = field(default_factory=dict)

    def to_jsonable(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "spot": self.spot,
            "hedge": self.hedge,
            "funding_countdown": self.funding_countdown,
            "is_halted": self.is_halted,
            "halt_reasons": self.halt_reasons,
            "users": {
                u: {
                    "positions": v.positions,
                    "orders": v.orders,
                    "portfolio_greeks": v.portfolio_greeks,
                    "balance": v.balance,
                }
                for u, v in self.users.items()
            },
        }


# In-process latest snapshot. Updated atomically (replace, not mutate).
_latest: Snapshot | None = None


def current_snapshot() -> Snapshot | None:
    """Return the most recent snapshot, or None if none has been built yet."""
    return _latest


async def build_snapshot(components: Any) -> Snapshot:
    """Construct one canonical snapshot from a small set of bulk reads."""
    spot_prices: dict[str, float] = dict(components.get_spot_prices() or {})

    risk_engine = components.risk_engine
    is_halted = bool(getattr(risk_engine, "is_halted", False))
    halt_reasons = [
        r.value if hasattr(r, "value") else str(r)
        for r in getattr(risk_engine, "halt_reasons", [])
    ]

    # Hedge status — bounded by number of assets, not users.
    hedge: dict[str, Any] = {}
    if components.hedge_engine:
        try:
            hedge_assets = await state.get_open_position_assets()
            for asset in (hedge_assets or ["BTC"]):
                raw_hedge = await components.hedge_engine.get_hedge_status(asset)
                hedge[asset] = serialize_hedge_status(raw_hedge)
        except Exception:
            logger.debug("snapshot: hedge status read failed", exc_info=True)

    funding_countdown = round(
        components.funding_engine.seconds_until_next_settlement
        if components.funding_engine else 0
    )

    # ── Bulk reads (4) ──
    positions = await state.get_open_positions()
    orders = await state.get_open_orders()

    # Group by user.
    pos_by_user: dict[str, list[Any]] = {}
    for p in positions:
        pos_by_user.setdefault(p.user, []).append(p)
    ord_by_user: dict[str, list[Any]] = {}
    for o in orders:
        ord_by_user.setdefault(o.user, []).append(o)
    users = sorted(set(pos_by_user) | set(ord_by_user))

    accounts = await state.get_accounts_by_users(users)
    order_margins = await state.total_order_margin_reserved_by_users(users)

    # ── Per-user view (pure compute) ──
    options_book = components.options_book
    user_views: dict[str, UserView] = {}
    for u in users:
        raw_positions = pos_by_user.get(u, [])
        raw_orders = ord_by_user.get(u, [])

        positions_view = [
            _serialize_position_live(p, spot_prices.get(p.asset), options_book)
            for p in raw_positions
        ]
        orders_view = [serialize_order(o) for o in raw_orders]
        portfolio_greeks = _compute_portfolio_greeks_live(
            raw_positions, spot_prices, options_book,
        )
        balance = _compute_user_balance(
            account=accounts.get(u),
            positions=raw_positions,
            order_margin=order_margins.get(u, 0.0),
            spot_prices=spot_prices,
            options_book=options_book,
        )
        user_views[u] = UserView(
            positions=positions_view,
            orders=orders_view,
            portfolio_greeks=portfolio_greeks,
            balance=balance,
        )

    return Snapshot(
        timestamp=time.time(),
        spot=spot_prices,
        hedge=hedge,
        funding_countdown=funding_countdown,
        is_halted=is_halted,
        halt_reasons=halt_reasons,
        users=user_views,
    )


async def rebuild_user_view(user: str, components: Any) -> UserView | None:
    """Fast-path refresh of a single user's view.

    Called from the Pub/Sub subscriber on every commit hint. Issues a
    handful of small per-user reads — much cheaper than rebuilding the
    full snapshot — and also patches the result into the in-process
    `_latest` snapshot so any client that lands on the 1s broadcast tick
    next sees the same value the event-driven push delivered.

    Returns the freshly computed UserView, or None if the user has no
    account row (treated as "no state to push").
    """
    spot_prices: dict[str, float] = dict(components.get_spot_prices() or {})
    options_book = components.options_book

    raw_positions = await state.get_open_positions(user=user)
    raw_orders = await state.get_open_orders(user=user)
    account = await state.get_account_if_exists(user)
    order_margin = await state.total_order_margin_reserved(user)

    if account is None and not raw_positions and not raw_orders:
        return None

    view = UserView(
        positions=[
            _serialize_position_live(p, spot_prices.get(p.asset), options_book)
            for p in raw_positions
        ],
        orders=[serialize_order(o) for o in raw_orders],
        portfolio_greeks=_compute_portfolio_greeks_live(
            raw_positions, spot_prices, options_book,
        ),
        balance=_compute_user_balance(
            account=account,
            positions=raw_positions,
            order_margin=order_margin,
            spot_prices=spot_prices,
            options_book=options_book,
        ),
    )
    # Patch into the in-process snapshot so the next 1s broadcast tick
    # sees the same fresh view (avoids the user briefly seeing a stale
    # state if the broadcast fires right after our event push).
    if _latest is not None:
        _latest.users[user] = view
    return view


async def publish_snapshot(snap: Snapshot) -> None:
    """Replace the in-process pointer and (best-effort) push to Redis."""
    global _latest
    _latest = snap
    r = get_redis()
    if r is None:
        return
    try:
        payload = json.dumps(snap.to_jsonable(), default=str)
        await r.set(SNAPSHOT_REDIS_KEY, payload, ex=SNAPSHOT_REDIS_TTL_S)
    except Exception:
        logger.debug("snapshot: redis publish failed", exc_info=True)


async def start_snapshot_loop(components: Any) -> None:
    """Background task — builds and publishes a snapshot every tick."""
    logger.info("Snapshot loop starting (interval=%.2fs)", SNAPSHOT_INTERVAL_S)
    while True:
        try:
            snap = await build_snapshot(components)
            await publish_snapshot(snap)
        except Exception:
            logger.exception("Snapshot loop iteration failed")
        await asyncio.sleep(SNAPSHOT_INTERVAL_S)


# ── private helpers (mirror what api/ws.py used to do per-client) ──


def _serialize_position_live(pos: Any, spot: float | None, options_book: Any) -> dict[str, Any]:
    import types

    live = options_book.compute_live_mark_and_greeks(pos, spot)
    if live is None:
        return serialize_position(pos)
    mark, greeks = live
    shim = types.SimpleNamespace(
        id=pos.id, user=pos.user, asset=pos.asset, strike=pos.strike,
        option_type=pos.option_type, is_long=pos.is_long, size=pos.size,
        entry_mark=pos.entry_mark, current_mark=mark, current_spot=spot,
        margin_locked=pos.margin_locked, accumulated_funding=pos.accumulated_funding,
        status=pos.status, delta=greeks.delta, gamma=greeks.gamma,
        theta=greeks.theta, vega=greeks.vega, opened_at=pos.opened_at,
    )
    return serialize_position(shim)


def _compute_portfolio_greeks_live(
    positions: list[Any], spot_prices: dict[str, float], options_book: Any,
) -> dict[str, Any]:
    net_delta = 0.0
    net_gamma = 0.0
    net_theta = 0.0
    net_vega = 0.0
    for pos in positions:
        sign = 1.0 if pos.is_long else -1.0
        live = options_book.compute_live_mark_and_greeks(pos, spot_prices.get(pos.asset))
        if live is None:
            d, g, t, v = pos.delta, pos.gamma, pos.theta, pos.vega
        else:
            _mark, greeks = live
            d, g, t, v = greeks.delta, greeks.gamma, greeks.theta, greeks.vega
        net_delta += sign * d * pos.size
        net_gamma += sign * g * pos.size
        net_theta += sign * t * pos.size
        net_vega += sign * v * pos.size
    return {
        "net_delta": round(net_delta, 6),
        "net_gamma": round(net_gamma, 8),
        "net_theta": round(net_theta, 4),
        "net_vega": round(net_vega, 4),
        "position_count": len(positions),
    }


def _compute_user_balance(
    *,
    account: Any,
    positions: list[Any],
    order_margin: float,
    spot_prices: dict[str, float],
    options_book: Any,
) -> dict[str, Any] | None:
    """Cash / equity / margin / withdrawable computed against live marks.

    Same formula as the legacy `_compute_live_balance` in api/ws.py, but
    fed from already-loaded inputs (no per-user DB queries).
    margin_locked is summed from the loaded positions — equivalent to
    `state.total_margin_locked(user=...)` because that helper just
    aggregates the same column.
    """
    if account is None:
        return None
    cash = float(account.cash_balance)
    live_equity = cash
    margin_locked = 0.0
    for pos in positions:
        spot = spot_prices.get(pos.asset)
        live = options_book.compute_live_mark_and_greeks(pos, spot)
        mark = live[0] if live is not None else pos.current_mark
        sign = 1.0 if pos.is_long else -1.0
        live_equity += sign * mark * pos.size - pos.accumulated_funding
        margin_locked += pos.margin_locked
    withdrawable = max(0.0, live_equity - margin_locked - order_margin)
    return {
        "cashBalance": round(cash, 6),
        "equity": round(live_equity, 6),
        "marginLocked": round(margin_locked, 6),
        "withdrawable": round(withdrawable, 6),
        "marginState": account.margin_state,
    }
