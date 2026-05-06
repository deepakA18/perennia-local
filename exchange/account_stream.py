"""Pacifica `account_positions` stream → local perp-position state.

Replaces the post-fill local update + periodic REST sync pattern in
hedge_engine with push-based state. After this is wired:

  - Hedge order fills propagate to `state._perp_positions` via this
    stream within ~100ms (vs the previous "post-fill local update +
    eventual REST reconciliation" path).

  - On reconnect, Pacifica re-sends a snapshot — local state self-heals
    after any disconnection without us needing manual sync calls.

  - The existing `hedge_engine.sync_perp_position` REST path stays as a
    fallback during WS outages, so push-based and pull-based sync
    coexist safely.

Pacifica's snapshot semantics: each `account_positions` message
represents the FULL current state of open positions. Symbols missing
from the message are NOT open. So our handler must zero out tracked
symbols that disappear, not just update those present.

Example payload:
    {
      "channel": "account_positions",
      "data": [
        {"s": "BTC", "d": "bid", "a": "0.00022", "p": "87185", ...},
      ],
      "li": 1559395580
    }

Field mapping:
  s — symbol (e.g. "BTC")
  d — direction ("bid" = long, "ask" = short)
  a — position amount (decimal string)
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Iterable

import engine.state as state

logger = logging.getLogger(__name__)


def make_account_positions_handler(
    *,
    tracked_symbols: Iterable[str],
) -> Callable[[str, Any], Awaitable[None]]:
    """Build an `account_positions` callback for PacificaWebSocket.on().

    `tracked_symbols` is the set of assets we care about — typically
    `Components.active_symbols`. Symbols outside this set get logged but
    not stored. Symbols inside it that are MISSING from a snapshot get
    zeroed (Pacifica says they're closed).
    """
    tracked = {s.upper() for s in tracked_symbols}

    async def _on_account_positions(channel: str, data: Any) -> None:
        # Pacifica wraps the data list in a `{"data": [...], "li": ...}`
        # envelope. Our PacificaWebSocket._dispatch passes through the
        # raw message's `data` field — but for top-level passthrough
        # (msg.get("data", msg)) the unwrapping may have already happened.
        # Handle both shapes defensively.
        positions: list[dict[str, Any]]
        if isinstance(data, list):
            positions = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            inner = data.get("data")
            if isinstance(inner, list):
                positions = [x for x in inner if isinstance(x, dict)]
            else:
                logger.warning(
                    "Unexpected account_positions payload shape: %s",
                    list(data.keys()) if isinstance(data, dict) else type(data),
                )
                return
        else:
            logger.warning(
                "Unexpected account_positions payload type: %s", type(data),
            )
            return

        seen_symbols: set[str] = set()
        for item in positions:
            symbol = str(item.get("s", "")).upper()
            if not symbol:
                continue
            try:
                amount = float(item.get("a", "0"))
            except (TypeError, ValueError):
                logger.warning(
                    "account_positions: bad amount for %s: %s", symbol, item.get("a"),
                )
                continue

            side = item.get("d")
            # "bid" = long (we own the asset), "ask" = short (we owe).
            # `state._perp_positions` uses signed: positive = long.
            if side == "bid":
                signed_size = amount
            elif side == "ask":
                signed_size = -amount
            else:
                logger.warning(
                    "account_positions: unknown side %r for %s", side, symbol,
                )
                continue

            state.update_perp_position(symbol, signed_size)
            seen_symbols.add(symbol)

        # Any tracked symbol NOT in the snapshot has zero position now.
        # Pacifica's snapshot semantics: each message is the full current
        # state, so absence = closed.
        for symbol in tracked:
            if symbol not in seen_symbols:
                state.update_perp_position(symbol, 0.0)

        logger.debug(
            "account_positions applied: %d positions, %d zeroed",
            len(seen_symbols), len(tracked - seen_symbols),
        )

    return _on_account_positions
