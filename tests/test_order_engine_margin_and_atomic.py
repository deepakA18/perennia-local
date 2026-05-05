"""Audit-fix tests for order_engine #4 (margin reservation includes hedge
cost) and #5 (atomic fill insert + order update).

#4: previously margin_reserved for long market orders used raw quote ask,
    under-reserving by the hedge cost. Now uses effective_ask which
    includes hedge cost. Limit orders still use limit_price (already the
    user's hard ceiling).

#5: previously _settle_fill did three separate DB transactions: open_position,
    add_order_fill, update_order. Now uses one transaction for the fill
    insert + order update via state.record_fill_and_update_order_atomic,
    closing the failure window between fill and order-status update.
"""

from __future__ import annotations

import inspect

import pytest

import engine.state as state
from engine.order_engine import OrderEngine, OrderInput
from engine.options_book import TradeError


# ── Shared fakes (similar to test_order_engine_pre_trade_checks.py) ──


class _Greeks:
    delta = 0.5
    gamma = 0.0
    theta = 0.0
    vega = 0.0
    rho = 0.0


class _Quote:
    ask = 100.0
    bid = 95.0
    ask_size = 10.0
    bid_size = 10.0
    mid = 97.5
    # Side-specific margins (audit fix).
    margin_required_long = 50.0
    margin_required_short = 75.0
    margin_required = 50.0
    greeks = _Greeks()


class FakeQuoteEngine:
    def quote(self, asset, strike, spot, option_type, **kwargs):
        return _Quote()


class FakeHedgeEngineWithCost:
    """Returns a fixed `total_cost` per call. This is what `_get_effective_price`
    divides by the option size to derive `hedge_per_unit`. So with total_cost=15
    and size=1, hedge_per_unit=15 and effective_ask = quote.ask + 15."""

    def __init__(self, total_cost: float):
        self.total_cost = total_cost

    async def estimate_hedge_cost(self, asset, delta_amount):
        return {
            "available": True,
            "total_cost": self.total_cost,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }


class FakeOptionsBook:
    r = 0.0
    f = 1 / 8760

    async def open_position(self, **kwargs):
        return {"position": {"id": "pos-1"}}


class _PassingRisk:
    """Validate + capacity pass; not halted. Surface for testing margin only."""
    is_halted = False
    halt_reasons = []

    async def refresh_account_state(self, user, spots):
        return []

    async def validate_new_position(self, **kwargs):
        return True, "ok"

    async def check_capacity_for_new_position(self, **kwargs):
        return True, "ok"


def _make_engine(*, total_hedge_cost: float = 0.0) -> OrderEngine:
    engine = OrderEngine.__new__(OrderEngine)
    engine.quote_engine = FakeQuoteEngine()
    engine.risk_engine = _PassingRisk()
    engine.hedge_engine = FakeHedgeEngineWithCost(total_hedge_cost)
    engine.options_book = FakeOptionsBook()
    engine.get_spot_prices = lambda: {"BTC": 100_000.0}
    engine.get_fresh_spot = lambda asset, ttl: 100_000.0
    engine.get_vol = lambda asset: 0.5
    engine.quote_ttl_sec = 10.0
    return engine


def _make_input(**overrides) -> OrderInput:
    base = {
        "user": "alice",
        "asset": "BTC",
        "strike": 100_000.0,
        "option_type": "call",
        "is_long": True,
        "size": 1.0,
        "order_type": "market",
        "duration": "GTC",
    }
    base.update(overrides)
    return OrderInput(**base)


# ── Item 4: margin reservation includes hedge cost ──


class TestMarginReservationIncludesHedgeCost:
    """For long market orders, margin_reserved should equal
    max(margin_required, effective_ask) × size = max(50, 100 + hedge) × size."""

    @pytest.mark.asyncio
    async def test_long_market_reserves_with_hedge_cost(self, monkeypatch):
        captured: dict = {}

        async def stub_create_order(data):
            captured.update(data)
            class _O:
                id = "order-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_record_atomic(**kwargs):
            return None

        monkeypatch.setattr(state, "create_order", stub_create_order)
        monkeypatch.setattr(
            state, "record_fill_and_update_order_atomic", stub_record_atomic,
        )

        # Hedge cost $15/unit. ask=100. effective_ask = 100 + 15 = 115.
        # margin = max(50, 115) × size 1 = 115.
        engine = _make_engine(total_hedge_cost=15.0)
        await engine.submit_order(_make_input(order_type="market", size=1.0))

        assert captured["margin_reserved"] == pytest.approx(115.0), (
            f"Expected 115 (effective_ask × size), got {captured['margin_reserved']}. "
            "Margin reservation must include hedge cost for market orders."
        )

    @pytest.mark.asyncio
    async def test_long_market_with_zero_hedge_cost_matches_old_behavior(
        self, monkeypatch,
    ):
        """Sanity: when hedge cost is 0, margin matches the previous
        raw-ask behavior. This is the regression-guard for the common
        case where hedge cost is small."""
        captured: dict = {}

        async def stub_create_order(data):
            captured.update(data)
            class _O:
                id = "order-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_record_atomic(**kwargs):
            return None

        monkeypatch.setattr(state, "create_order", stub_create_order)
        monkeypatch.setattr(
            state, "record_fill_and_update_order_atomic", stub_record_atomic,
        )

        engine = _make_engine(total_hedge_cost=0.0)
        await engine.submit_order(_make_input(order_type="market", size=2.0))

        # With zero hedge cost: max(50, 100) × 2 = 200.
        assert captured["margin_reserved"] == pytest.approx(200.0)

    @pytest.mark.asyncio
    async def test_limit_order_reserves_at_limit_price_not_effective_ask(
        self, monkeypatch,
    ):
        """Limit orders use limit_price as the cap, NOT effective_ask.
        The user's max exposure is limit_price (they pay at most that).
        Adding hedge cost would over-reserve.

        We submit an unmarketable limit (below ask=100) so the order
        rests without entering the settle path — keeps the test focused
        on margin reservation only."""
        captured: dict = {}

        async def stub_create_order(data):
            captured.update(data)
            class _O:
                id = "order-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_get_order(order_id):
            return None

        monkeypatch.setattr(state, "create_order", stub_create_order)
        monkeypatch.setattr(state, "get_order", stub_get_order)

        # Limit at 80, ask=100, so not marketable → rests without settle.
        # margin_reserved should be limit_price × size = 80 × 1 = 80.
        # Without the audit fix, the formula would have been the same here
        # (limit orders already used limit_price); this test exists to lock
        # the behavior so a future change that makes margin "always include
        # hedge" doesn't accidentally over-reserve limit orders.
        engine = _make_engine(total_hedge_cost=15.0)
        await engine.submit_order(_make_input(
            order_type="limit", limit_price=80.0, size=1.0,
        ))

        assert captured["margin_reserved"] == pytest.approx(80.0), (
            f"Limit order margin should equal limit_price × size = 80, "
            f"got {captured['margin_reserved']}. Hedge cost must NOT be "
            "added on top of limit_price."
        )


class TestEffectiveComputedOnceAtSubmission:
    """Hoisting _get_effective_price means it's now called only once per
    submit_order, not once per per-type branch. Verify via call count."""

    @pytest.mark.asyncio
    async def test_estimate_hedge_cost_called_once_per_market_order(
        self, monkeypatch,
    ):
        call_counter = {"n": 0}

        class CountingHedge:
            async def estimate_hedge_cost(self, asset, delta_amount):
                call_counter["n"] += 1
                return {
                    "available": True,
                    "total_cost": 0.0,
                    "slippage_cost": 0.0,
                    "fee_cost": 0.0,
                }

        async def stub_create_order(data):
            class _O:
                id = "order-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_record_atomic(**kwargs):
            return None

        monkeypatch.setattr(state, "create_order", stub_create_order)
        monkeypatch.setattr(
            state, "record_fill_and_update_order_atomic", stub_record_atomic,
        )

        engine = _make_engine()
        engine.hedge_engine = CountingHedge()
        await engine.submit_order(_make_input(order_type="market"))

        assert call_counter["n"] == 1, (
            f"estimate_hedge_cost called {call_counter['n']}× — should be 1× "
            "after the audit-fix hoist (was previously called both at "
            "margin reservation time and again in the market-order branch)."
        )


# ── Item 5: atomic fill + order update ──


class TestRecordFillAndUpdateOrderAtomic:
    """The new state helper combines OrderFill insert + OptionsOrder update
    in a single transaction. Verifies the function exists, is async, and
    has the expected signature."""

    def test_function_exists_in_state_module(self):
        assert hasattr(state, "record_fill_and_update_order_atomic")

    def test_is_async_coroutine(self):
        assert inspect.iscoroutinefunction(state.record_fill_and_update_order_atomic)

    def test_signature_is_keyword_only(self):
        sig = inspect.signature(state.record_fill_and_update_order_atomic)
        # All three params should be keyword-only — protects against
        # accidentally passing them positionally with the wrong order.
        for name in ("fill_data", "order_id", "order_update"):
            param = sig.parameters[name]
            assert param.kind == inspect.Parameter.KEYWORD_ONLY, (
                f"{name} must be keyword-only"
            )

    def test_uses_explicit_session_begin(self):
        """Source contract: the function must wrap both writes in one
        explicit transaction. Without session.begin(), the writes could
        commit independently and the atomicity claim is empty."""
        src = inspect.getsource(state.record_fill_and_update_order_atomic)
        assert "session.begin()" in src
        # Both writes must be inside the same begin block.
        begin_idx = src.find("session.begin()")
        # We expect: session.add(OrderFill(...)) and update(OptionsOrder)
        # both AFTER session.begin().
        assert "OrderFill" in src[begin_idx:]
        assert "update(OptionsOrder)" in src[begin_idx:]

    def test_raises_on_missing_order(self):
        """Source contract: if rowcount == 0 on the order update, raise.
        Matches the existing update_order contract — silent missing-order
        would corrupt state."""
        src = inspect.getsource(state.record_fill_and_update_order_atomic)
        assert "rowcount == 0" in src
        assert "ValueError" in src


class TestSettleFillUsesAtomicHelper:
    """_settle_fill should now use the atomic helper. Source-inspection
    only — full behavior test would require a real DB."""

    def test_settle_fill_calls_atomic_helper(self):
        src = inspect.getsource(OrderEngine._settle_fill)
        assert "record_fill_and_update_order_atomic" in src

    def test_settle_fill_no_longer_calls_separate_add_fill_and_update(self):
        """Pin that we don't accidentally regress to the two-call pattern.
        We assert on the actual call shape `state.add_order_fill(`, not a
        bare substring — comments referencing the old API are fine."""
        src = inspect.getsource(OrderEngine._settle_fill)
        assert "state.add_order_fill(" not in src, (
            "_settle_fill should no longer call add_order_fill — use "
            "record_fill_and_update_order_atomic instead."
        )
        # We don't assert on `state.update_order(` because future non-fill
        # branches could legitimately call it. The strong signal is the
        # presence of the atomic helper (covered by the test above).
