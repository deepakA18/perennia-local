"""Tests for OrderEngine.precheck_batch — combined pre-trade gate for
multi-leg strategies.

Single-leg `submit_order` runs margin / OI / delta / position-count
gates per leg. Submitted sequentially, leg N+1 sees state already
mutated by leg N — so a strategy that needs $X combined can have leg 1
fill (consuming margin), leg 2 reject for "insufficient margin", and
the frontend rollback path can't undo a filled leg. These tests pin
the precheck behavior that catches that pattern up front.
"""

from __future__ import annotations

import pytest

from engine.order_engine import OrderEngine, OrderInput
from engine.state import AccountMarginState


# ── Shared fakes ──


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
    margin_required_long = 50.0
    margin_required_short = 75.0
    margin_required = 50.0
    greeks = _Greeks()


class FakeQuoteEngine:
    def quote(self, asset, strike, spot, option_type, **kwargs):
        return _Quote()


class _FakeHedgeConfig:
    max_order_size = 1.0


class FakeHedgeEngineAvailable:
    config = _FakeHedgeConfig()

    async def estimate_hedge_cost(self, asset, delta_amount):
        return {
            "available": True,
            "total_cost": 0.0,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }


class FakeHedgeEngineUnavailable:
    """Pacifica book is empty / no liquidity for the asset."""

    config = _FakeHedgeConfig()

    async def estimate_hedge_cost(self, asset, delta_amount):
        return {
            "available": False,
            "total_cost": 0.0,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }


class FakeRisk:
    """Permissive defaults — override per-test attrs to drive a path."""

    is_halted = False
    halt_reasons: list = []
    effective_max_size_per_position = 10.0
    effective_max_total_oi = 1_000_000.0
    effective_max_portfolio_delta = 1_000_000.0

    class _Config:
        max_positions_per_user = 20

    config = _Config()

    async def refresh_account_state(self, user, spots):
        return []


class FakeAccount:
    margin_state = AccountMarginState.NORMAL


def _make_engine(*, risk_engine=None) -> OrderEngine:
    engine = OrderEngine.__new__(OrderEngine)
    engine.quote_engine = FakeQuoteEngine()
    engine.risk_engine = risk_engine or FakeRisk()
    engine.hedge_engine = FakeHedgeEngineAvailable()
    engine.options_book = None
    engine.get_spot_prices = lambda: {"BTC": 100_000.0}
    engine.get_fresh_spot = lambda asset, ttl: 100_000.0
    engine.get_vol = lambda asset: 0.5
    engine.quote_ttl_sec = 10.0
    return engine


def _patch_state(monkeypatch, *, equity=10_000.0, position_margin=0.0,
                 order_margin=0.0, position_count=0, open_positions=None,
                 net_delta=0.0, account=None):
    if open_positions is None:
        open_positions = []

    async def _equity(user): return equity
    async def _pos_margin(user): return position_margin
    async def _ord_margin(user): return order_margin
    async def _pos_count(user): return position_count
    async def _open_pos(): return open_positions
    async def _net_delta(asset): return net_delta
    async def _get_account(user):
        return account if account is not None else FakeAccount()

    monkeypatch.setattr("engine.state.account_equity", _equity)
    monkeypatch.setattr("engine.state.total_margin_locked", _pos_margin)
    monkeypatch.setattr("engine.state.total_order_margin_reserved", _ord_margin)
    monkeypatch.setattr("engine.state.position_count", _pos_count)
    monkeypatch.setattr("engine.state.get_open_positions", _open_pos)
    monkeypatch.setattr("engine.state.net_delta", _net_delta)
    monkeypatch.setattr("engine.state.get_account", _get_account)


def _market_leg(**overrides) -> OrderInput:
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


# ── Happy paths ──


class TestSingleLegFits:
    @pytest.mark.asyncio
    async def test_single_leg_within_margin_passes(self, monkeypatch):
        _patch_state(monkeypatch, equity=1000.0)
        engine = _make_engine()

        result = await engine.precheck_batch("alice", [_market_leg(size=1.0)])
        assert result["ok"] is True
        # Long market call: margin_per_unit = max(50, 100) = 100, size 1 → 100.
        assert result["total_margin_required"] == pytest.approx(100.0)


class TestCombinedLegsFit:
    @pytest.mark.asyncio
    async def test_two_legs_combined_within_margin_passes(self, monkeypatch):
        _patch_state(monkeypatch, equity=1000.0)
        engine = _make_engine()

        result = await engine.precheck_batch(
            "alice",
            [_market_leg(size=1.0), _market_leg(size=2.0, strike=110_000.0)],
        )
        assert result["ok"] is True
        # 100 + 200 = 300 combined.
        assert result["total_margin_required"] == pytest.approx(300.0)
        assert result["free_margin"] == pytest.approx(1000.0)


# ── The bug we're fixing ──


class TestCombinedExceedsMargin:
    """The exact pattern that causes orphan positions in sequential
    submission: each leg passes individually, but combined they don't."""

    @pytest.mark.asyncio
    async def test_combined_exceeds_free_margin_rejects(self, monkeypatch):
        # 432 free, leg 1 needs 100 (passes alone), leg 2 needs 800 (would
        # pass alone if leg 1 weren't there). Sum 900 > 432 → reject.
        _patch_state(monkeypatch, equity=432.0)
        engine = _make_engine()

        result = await engine.precheck_batch(
            "alice",
            [_market_leg(size=1.0), _market_leg(size=8.0, strike=110_000.0)],
        )
        assert result["ok"] is False
        assert "Insufficient margin" in result["reason"]
        assert result["total_margin_required"] == pytest.approx(900.0)
        assert result["free_margin"] == pytest.approx(432.0)

    @pytest.mark.asyncio
    async def test_existing_positions_consume_margin(self, monkeypatch):
        # Equity 1000, but 800 already locked → only 200 free.
        # 2-leg strategy needing 300 → reject.
        _patch_state(monkeypatch, equity=1000.0, position_margin=800.0)
        engine = _make_engine()

        result = await engine.precheck_batch(
            "alice",
            [_market_leg(size=1.0), _market_leg(size=2.0, strike=110_000.0)],
        )
        assert result["ok"] is False
        assert result["free_margin"] == pytest.approx(200.0)


# ── Per-leg gates that still apply at the batch level ──


class TestPerLegSizeCap:
    @pytest.mark.asyncio
    async def test_single_oversized_leg_rejects_batch(self, monkeypatch):
        _patch_state(monkeypatch, equity=1_000_000.0)
        engine = _make_engine()
        # max per position = 10; submit a 15-size leg.
        result = await engine.precheck_batch("alice", [_market_leg(size=15.0)])
        assert result["ok"] is False
        assert "exceeds max" in result["reason"]


class TestCombinedPositionCount:
    @pytest.mark.asyncio
    async def test_adding_legs_breaches_max_positions(self, monkeypatch):
        # max_positions_per_user = 20, user has 19, batch adds 2 → 21 > 20.
        _patch_state(monkeypatch, equity=1_000_000.0, position_count=19)
        engine = _make_engine()

        result = await engine.precheck_batch(
            "alice",
            [_market_leg(size=1.0), _market_leg(size=1.0, strike=110_000.0)],
        )
        assert result["ok"] is False
        assert "max positions" in result["reason"]


# ── Halt / account-state gates ──


class TestHaltedRejects:
    @pytest.mark.asyncio
    async def test_halted_protocol_rejects_all_legs(self, monkeypatch):
        _patch_state(monkeypatch)
        risk = FakeRisk()
        risk.is_halted = True
        engine = _make_engine(risk_engine=risk)

        result = await engine.precheck_batch("alice", [_market_leg()])
        assert result["ok"] is False
        assert result["reason"] == "trading_halted"


class TestCloseOnlyRejects:
    @pytest.mark.asyncio
    async def test_close_only_account_rejects_new_legs(self, monkeypatch):
        account = FakeAccount()
        account.margin_state = AccountMarginState.CLOSE_ONLY
        _patch_state(monkeypatch, account=account)
        engine = _make_engine()

        result = await engine.precheck_batch("alice", [_market_leg()])
        assert result["ok"] is False
        assert result["reason"] == "close_only_freeze"


class TestMaintenanceBreachRejects:
    @pytest.mark.asyncio
    async def test_partial_liquidation_rejects(self, monkeypatch):
        account = FakeAccount()
        account.margin_state = AccountMarginState.PARTIAL_LIQUIDATION
        _patch_state(monkeypatch, account=account)
        engine = _make_engine()

        result = await engine.precheck_batch("alice", [_market_leg()])
        assert result["ok"] is False
        assert result["reason"] == "maintenance_breach"


# ── Inputs ──


class TestEmptyLegs:
    @pytest.mark.asyncio
    async def test_no_legs_rejects(self, monkeypatch):
        _patch_state(monkeypatch)
        engine = _make_engine()
        result = await engine.precheck_batch("alice", [])
        assert result["ok"] is False
        assert result["reason"] == "no_legs"


class TestNoAccount:
    @pytest.mark.asyncio
    async def test_missing_account_rejects(self, monkeypatch):
        async def _no_account(user): return None
        monkeypatch.setattr("engine.state.get_account", _no_account)
        # Other patches still needed for the early return path.
        monkeypatch.setattr("engine.state.account_equity", lambda u: 0)
        engine = _make_engine()
        result = await engine.precheck_batch("alice", [_market_leg()])
        assert result["ok"] is False
        assert result["reason"] == "account_not_found"


# ── Limit-price reference for margin ──


class TestLimitOrderUsesLimitPrice:
    """Limit orders compute margin against limit_price, not effective
    price — same behavior as submit_order. A limit at 200 reserves
    more than a market order at the 100 ask."""

    @pytest.mark.asyncio
    async def test_limit_price_drives_long_margin(self, monkeypatch):
        _patch_state(monkeypatch, equity=1000.0)
        engine = _make_engine()

        result = await engine.precheck_batch(
            "alice",
            [_market_leg(order_type="limit", limit_price=200.0)],
        )
        assert result["ok"] is True
        # Long limit at 200: margin = max(50, 200) = 200.
        assert result["total_margin_required"] == pytest.approx(200.0)


# ── Hedge-depth gate ──


class TestHedgeDepthRejects:
    """Pre-flight rejects orders whose hedge can't be absorbed by Pacifica.
    Without this gate, the order_engine would submit, the hedge_engine would
    fail to fill, three failures in a row would arm the 60s global halt —
    a sticky failure mode for users despite individual orders being valid."""

    @pytest.mark.asyncio
    async def test_unavailable_hedge_rejects_with_actionable_reason(self, monkeypatch):
        _patch_state(monkeypatch, equity=1_000_000.0)
        engine = _make_engine()
        engine.hedge_engine = FakeHedgeEngineUnavailable()

        result = await engine.precheck_batch("alice", [_market_leg(size=1.0)])

        assert result["ok"] is False
        assert "liquidity" in result["reason"].lower()
        assert "BTC" in result["reason"]

    @pytest.mark.asyncio
    async def test_delta_neutral_combo_skips_hedge_check(self, monkeypatch):
        """A long+short pair with offsetting deltas adds no incremental hedge
        work — the gate should not fire even on an empty Pacifica book."""
        _patch_state(monkeypatch, equity=1_000_000.0)
        engine = _make_engine()
        engine.hedge_engine = FakeHedgeEngineUnavailable()

        result = await engine.precheck_batch(
            "alice",
            [
                _market_leg(is_long=True, size=1.0),
                _market_leg(is_long=False, size=1.0),
            ],
        )

        # Net delta_by_asset[BTC] == 0 → no estimate_hedge_cost call.
        assert result["ok"] is True
