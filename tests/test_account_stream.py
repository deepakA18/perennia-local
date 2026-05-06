"""Tests for exchange/account_stream.py — the Pacifica
`account_positions` snapshot handler.

The handler is the bridge from Pacifica's push-based account state to
our local `_perp_positions` dict. It must:
  - Map `d="bid"` → positive size, `d="ask"` → negative size
  - Zero tracked symbols that disappear from a snapshot (closed
    positions). This is load-bearing for hedge correctness.
  - Survive malformed payloads without crashing the WS listener.
"""

from __future__ import annotations

import pytest

import engine.state as state
from exchange.account_stream import make_account_positions_handler


@pytest.fixture(autouse=True)
def _clean_perp_positions():
    """Each test starts with the perp-positions dict in a known state."""
    state._perp_positions.clear()
    yield
    state._perp_positions.clear()


class TestSnapshotApplication:
    @pytest.mark.asyncio
    async def test_long_position_stored_as_positive(self):
        """direction=bid → user is long → state stored as +amount."""
        handler = make_account_positions_handler(tracked_symbols={"BTC", "ETH"})
        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "0.5", "p": "100000", "t": 1},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_short_position_stored_as_negative(self):
        """direction=ask → user is short → state stored as -amount."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})
        await handler("account_positions", [
            {"s": "BTC", "d": "ask", "a": "0.3", "p": "100000", "t": 1},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(-0.3)

    @pytest.mark.asyncio
    async def test_multiple_positions_independent(self):
        handler = make_account_positions_handler(
            tracked_symbols={"BTC", "ETH", "SOL"},
        )
        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "0.5", "p": "100000", "t": 1},
            {"s": "ETH", "d": "ask", "a": "2.0", "p": "3000", "t": 1},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(0.5)
        assert state.get_perp_position("ETH") == pytest.approx(-2.0)


class TestSnapshotZerosMissingSymbols:
    """Pacifica's snapshot semantics: each message is the FULL current
    state. Symbols absent from the data list are NOT open. This is the
    most subtle requirement of the handler — a position that closes
    appears as a missing symbol in the next snapshot, not as a
    `data: [{closed}]` notification."""

    @pytest.mark.asyncio
    async def test_empty_snapshot_zeros_all_tracked(self):
        """data: [] means every position is closed — every tracked
        symbol must zero out."""
        # Pre-populate with non-zero positions.
        state.update_perp_position("BTC", 1.5)
        state.update_perp_position("ETH", -2.0)

        handler = make_account_positions_handler(tracked_symbols={"BTC", "ETH"})
        await handler("account_positions", [])

        assert state.get_perp_position("BTC") == 0.0
        assert state.get_perp_position("ETH") == 0.0

    @pytest.mark.asyncio
    async def test_partial_snapshot_zeros_missing_symbols(self):
        """If we tracked BTC + ETH and the snapshot only has BTC, ETH
        closed — must be zeroed."""
        state.update_perp_position("BTC", 0.1)
        state.update_perp_position("ETH", 1.5)

        handler = make_account_positions_handler(tracked_symbols={"BTC", "ETH"})
        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "0.5", "p": "100000", "t": 1},
        ])

        assert state.get_perp_position("BTC") == pytest.approx(0.5)
        assert state.get_perp_position("ETH") == 0.0, (
            "ETH missing from snapshot → must be zeroed (Pacifica's "
            "snapshot semantics: absence = closed)"
        )

    @pytest.mark.asyncio
    async def test_untracked_symbol_in_snapshot_does_not_pollute(self):
        """If Pacifica streams a position for a symbol we don't track
        (e.g., SOL when we only track BTC/ETH), it gets stored but
        doesn't break tracked-symbol zeroing."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})
        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "0.5", "p": "100000", "t": 1},
            {"s": "SOL", "d": "bid", "a": "10.0", "p": "200", "t": 1},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(0.5)
        # SOL is stored even though untracked — Pacifica is the source
        # of truth for any account this WS subscribes to.
        assert state.get_perp_position("SOL") == pytest.approx(10.0)


class TestPayloadShapes:
    """Defensive parsing: malformed payloads must NOT crash the WS
    listener (which would kill the whole feed)."""

    @pytest.mark.asyncio
    async def test_dict_envelope_shape_is_unwrapped(self):
        """Some message paths pass the full envelope `{"data": [...]}`."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})
        await handler("account_positions", {"data": [
            {"s": "BTC", "d": "bid", "a": "0.5", "p": "100000", "t": 1},
        ], "li": 12345})
        assert state.get_perp_position("BTC") == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_unexpected_payload_type_logs_and_returns(self):
        """Non-list, non-dict payload (e.g., a string from a buggy
        upstream) gets logged but doesn't raise."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})
        # Pre-populate so we can verify state is untouched.
        state.update_perp_position("BTC", 1.0)
        # Should NOT raise.
        await handler("account_positions", "garbage")
        assert state.get_perp_position("BTC") == 1.0  # unchanged

    @pytest.mark.asyncio
    async def test_position_with_missing_amount_is_skipped(self):
        """A malformed position entry (missing 'a' or 's') is skipped,
        not allowed to corrupt state for that symbol."""
        handler = make_account_positions_handler(tracked_symbols={"BTC", "ETH"})
        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "0.5", "t": 1},  # ok
            {"s": "ETH", "d": "bid", "a": "not-a-number", "t": 1},  # bad amount
        ])
        assert state.get_perp_position("BTC") == pytest.approx(0.5)
        # ETH had a bad payload — handler should have skipped it AND
        # then zeroed it (because ETH wasn't successfully seen).
        assert state.get_perp_position("ETH") == 0.0

    @pytest.mark.asyncio
    async def test_position_with_unknown_side_is_skipped(self):
        """Pacifica only emits 'bid' or 'ask'. Anything else is bad
        data — skip the entry rather than guess a default sign."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})
        await handler("account_positions", [
            {"s": "BTC", "d": "weird", "a": "0.5", "p": "100000", "t": 1},
        ])
        # Skipped → BTC was not "seen" → falls into the "tracked but
        # missing" path and gets zeroed.
        assert state.get_perp_position("BTC") == 0.0


class TestSidemap:
    """Concrete check on the bid/ask → signed mapping. Pacifica's
    convention is `d=bid` for long, `d=ask` for short — same as their
    REST API."""

    @pytest.mark.asyncio
    async def test_bid_then_ask_overrides_correctly(self):
        """A second snapshot showing the position flipped from long to
        short must correctly negate the local state."""
        handler = make_account_positions_handler(tracked_symbols={"BTC"})

        await handler("account_positions", [
            {"s": "BTC", "d": "bid", "a": "1.0", "p": "100000", "t": 1},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(1.0)

        # New snapshot: same symbol, opposite side.
        await handler("account_positions", [
            {"s": "BTC", "d": "ask", "a": "1.0", "p": "100000", "t": 2},
        ])
        assert state.get_perp_position("BTC") == pytest.approx(-1.0)
