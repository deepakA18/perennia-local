"""H-Batch B: risk-engine hardening (H6 capacity, H7 strike-aware spread)."""

from dataclasses import dataclass

import pytest

from core.margin import compute_spread_margin
from core.types import Leg, OptionType, Side
from engine.risk_engine import RiskConfig, RiskEngine


@dataclass
class _FakePosition:
    """Minimal fake for state.get_open_positions return type."""
    asset: str
    size: float
    is_long: bool = True
    delta: float = 0.0


class TestCapacityCheckOI:
    @pytest.fixture
    def risk_engine(self):
        return RiskEngine(config=RiskConfig(max_total_oi=10.0, max_portfolio_delta=100.0))

    @pytest.mark.asyncio
    async def test_allows_below_oi_limit(self, risk_engine, monkeypatch):
        existing = [_FakePosition(asset="BTC", size=3.0)]

        async def fake_get_open_positions(**kwargs):
            return existing
        async def fake_net_delta(asset):
            return 0.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=2.0, expected_delta=0.0,
        )
        assert ok is True
        assert reason == "ok"

    @pytest.mark.asyncio
    async def test_rejects_when_oi_would_exceed_limit(self, risk_engine, monkeypatch):
        existing = [_FakePosition(asset="BTC", size=8.0)]

        async def fake_get_open_positions(**kwargs):
            return existing
        async def fake_net_delta(asset):
            return 0.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 8 + 5 = 13 > max_total_oi=10
        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=5.0, expected_delta=0.0,
        )
        assert ok is False
        assert reason == "oi_breach"

    @pytest.mark.asyncio
    async def test_at_limit_boundary(self, risk_engine, monkeypatch):
        existing = [_FakePosition(asset="BTC", size=8.0)]

        async def fake_get_open_positions(**kwargs):
            return existing
        async def fake_net_delta(asset):
            return 0.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 8 + 2 = 10, exactly at limit → allowed (strict >, not >=).
        ok, _ = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=2.0, expected_delta=0.0,
        )
        assert ok is True


class TestCapacityCheckDelta:
    @pytest.fixture
    def risk_engine(self):
        return RiskEngine(config=RiskConfig(max_total_oi=1000.0, max_portfolio_delta=10.0))

    @pytest.mark.asyncio
    async def test_rejects_when_net_delta_would_exceed_limit_positive(
        self, risk_engine, monkeypatch,
    ):
        async def fake_get_open_positions(**kwargs):
            return []
        async def fake_net_delta(asset):
            return 8.0  # already 8 long
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 8 + 5 = 13 > max_portfolio_delta=10
        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=1.0, expected_delta=5.0,
        )
        assert ok is False
        assert reason == "delta_breach"

    @pytest.mark.asyncio
    async def test_rejects_when_net_delta_would_exceed_limit_negative(
        self, risk_engine, monkeypatch,
    ):
        async def fake_get_open_positions(**kwargs):
            return []
        async def fake_net_delta(asset):
            return -8.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # -8 + (-5) = -13, |...| = 13 > 10
        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=1.0, expected_delta=-5.0,
        )
        assert ok is False
        assert reason == "delta_breach"

    @pytest.mark.asyncio
    async def test_allows_when_within_delta_limit(self, risk_engine, monkeypatch):
        async def fake_get_open_positions(**kwargs):
            return []
        async def fake_net_delta(asset):
            return 3.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 3 + 4 = 7 < 10, ok.
        ok, _ = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=1.0, expected_delta=4.0,
        )
        assert ok is True

    @pytest.mark.asyncio
    async def test_rejects_offsetting_does_not_reduce(self, risk_engine, monkeypatch):
        """When existing net delta is already over limit, even reducing it
        by adding a contra position leaves it over limit. Test: capacity
        check sees post-trade state, doesn't reason about direction."""
        async def fake_get_open_positions(**kwargs):
            return []
        async def fake_net_delta(asset):
            return 100.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 100 + (-5) = 95, still > 10. Reject.
        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=1.0, expected_delta=-5.0,
        )
        assert ok is False
        assert reason == "delta_breach"


class TestSpreadMarginStrikeAwareSampling:
    """The spread margin computation must sample at every leg's strike, even
    when the strike lies outside the ±30% window around current spot."""

    def test_samples_at_every_leg_strike(self, monkeypatch):
        """Patch everlasting_price to record every spot it's called with;
        assert the call set includes every leg's strike."""
        from core import margin as margin_module
        sampled_spots: list[float] = []
        original = margin_module.everlasting_price

        def spy_price(S, *args, **kwargs):
            sampled_spots.append(S)
            return original(S, *args, **kwargs)
        monkeypatch.setattr(margin_module, "everlasting_price", spy_price)

        # Bull call spread: K1=$100, K2=$200, spot=$150 (window ±30% = [105, 195]).
        # K1=$100 lies OUTSIDE the old window; new code must still sample at $100.
        legs = [
            Leg(strike=100.0, option_type=OptionType.CALL, side=Side.LONG, size=1.0),
            Leg(strike=200.0, option_type=OptionType.CALL, side=Side.SHORT, size=1.0),
        ]
        compute_spread_margin(S=150.0, sigma=0.5, legs=legs)

        # Both leg strikes must appear in the sampled spot set.
        sampled_set = set(round(s, 4) for s in sampled_spots)
        assert 100.0 in sampled_set, f"K1=$100 should be sampled; got {sorted(sampled_set)[:10]}..."
        assert 200.0 in sampled_set, f"K2=$200 should be sampled; got {sorted(sampled_set)[:10]}..."

    def test_wide_spread_outside_30pct_window_produces_nontrivial_margin(self):
        """Spread with strikes outside ±30% should still produce a margin > 0
        (not artificially zero from missed sampling)."""
        legs = [
            Leg(strike=100.0, option_type=OptionType.CALL, side=Side.LONG, size=1.0),
            Leg(strike=200.0, option_type=OptionType.CALL, side=Side.SHORT, size=1.0),
        ]
        result = compute_spread_margin(S=150.0, sigma=0.5, legs=legs)
        assert result.initial_margin > 0.0

    def test_samples_at_strike_perturbations(self, monkeypatch):
        """Margin should also sample at ±5% around each strike to catch
        local gamma curvature."""
        from core import margin as margin_module
        sampled_spots: list[float] = []
        original = margin_module.everlasting_price

        def spy_price(S, *args, **kwargs):
            sampled_spots.append(S)
            return original(S, *args, **kwargs)
        monkeypatch.setattr(margin_module, "everlasting_price", spy_price)

        legs = [
            Leg(strike=100.0, option_type=OptionType.CALL, side=Side.LONG, size=1.0),
            Leg(strike=200.0, option_type=OptionType.CALL, side=Side.SHORT, size=1.0),
        ]
        compute_spread_margin(S=150.0, sigma=0.5, legs=legs)

        sampled_set = set(round(s, 4) for s in sampled_spots)
        # ±5% perturbations around each strike: 95, 105, 190, 210.
        assert 95.0 in sampled_set
        assert 105.0 in sampled_set
        assert 190.0 in sampled_set
        assert 210.0 in sampled_set

    def test_samples_extend_to_50pct_each_side(self, monkeypatch):
        """Wide grid should extend ±50% around spot."""
        from core import margin as margin_module
        sampled_spots: list[float] = []
        original = margin_module.everlasting_price

        def spy_price(S, *args, **kwargs):
            sampled_spots.append(S)
            return original(S, *args, **kwargs)
        monkeypatch.setattr(margin_module, "everlasting_price", spy_price)

        legs = [
            Leg(strike=100.0, option_type=OptionType.CALL, side=Side.LONG, size=1.0),
            Leg(strike=110.0, option_type=OptionType.CALL, side=Side.SHORT, size=1.0),
        ]
        compute_spread_margin(S=100.0, sigma=0.5, legs=legs)

        sampled_set = set(round(s, 4) for s in sampled_spots)
        # ±50% range around spot=100: should include 50.0 and 150.0.
        assert 50.0 in sampled_set
        assert 150.0 in sampled_set
