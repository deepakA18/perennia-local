"""Portfolio-level margin in RiskEngine.

Exercises the (user, asset) grouping in
RiskEngine._compute_portfolio_margin_for_asset and the sigma resolver
_sigma_for_asset directly. These are the load-bearing helpers behind
refresh_account_state — testing them in isolation avoids needing a DB
or full async state machine.

Invariants pinned:
  - Σ per-position margin_locked == total_initial (load-bearing for
    state.get_withdrawable, which the rest of the platform uses to gate
    withdrawals).
  - All-long users keep today's premium-locked-at-entry semantics.
  - Spread users actually get the discount this work exists to deliver.
  - Mixed long+short respects long-margin floor (longs always cover their
    entry premium even if SPAN says less is enough).
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass

import pytest

from core.margin import compute_position_margin
from core.types import OptionType
from engine.risk_engine import RiskConfig, RiskEngine


@dataclass
class StubPos:
    """Minimal stand-in for a Position row. Field names match db.models.Position
    so the helper can read them via attribute access."""
    id: str
    asset: str
    strike: float
    size: float
    option_type: str  # "call"/"put"
    is_long: bool
    entry_mark: float
    entry_iv: float


def _run(coro):
    return asyncio.run(coro)


def _engine(*, vol_callback=None) -> RiskEngine:
    return RiskEngine(config=RiskConfig(), get_vol_for_asset=vol_callback)


def _sum_invariant(per_pos: dict[str, float], total: float) -> None:
    summed = sum(per_pos.values())
    assert math.isclose(summed, total, rel_tol=1e-9, abs_tol=1e-9), (
        f"per-position margins must sum to total: Σ={summed} vs total={total}"
    )


class TestSigmaResolution:
    def test_callback_takes_precedence_when_present(self):
        eng = _engine(vol_callback=lambda asset: 0.85)
        pos = StubPos("p1", "BTC", 100.0, 1.0, "call", True, 5.0, 0.30)
        assert eng._sigma_for_asset("BTC", [pos]) == 0.85

    def test_callback_none_falls_back_to_size_weighted_entry_iv(self):
        eng = _engine(vol_callback=None)
        # 1 BTC at IV 0.4, 3 BTC at IV 0.6 → weighted = (0.4 + 1.8)/4 = 0.55
        a = StubPos("a", "BTC", 100.0, 1.0, "call", True, 1.0, 0.4)
        b = StubPos("b", "BTC", 100.0, 3.0, "call", True, 1.0, 0.6)
        assert math.isclose(eng._sigma_for_asset("BTC", [a, b]), 0.55, rel_tol=1e-9)

    def test_callback_returning_none_falls_back(self):
        eng = _engine(vol_callback=lambda asset: None)
        pos = StubPos("p", "BTC", 100.0, 1.0, "call", True, 1.0, 0.5)
        assert eng._sigma_for_asset("BTC", [pos]) == 0.5

    def test_callback_returning_zero_or_negative_falls_back(self):
        eng = _engine(vol_callback=lambda asset: 0.0)
        pos = StubPos("p", "BTC", 100.0, 1.0, "call", True, 1.0, 0.5)
        assert eng._sigma_for_asset("BTC", [pos]) == 0.5

    def test_empty_positions_returns_default(self):
        eng = _engine(vol_callback=None)
        assert eng._sigma_for_asset("BTC", []) == 0.60


class TestEmptyAndSpotFallback:
    def test_empty_positions_returns_zero_margin(self):
        eng = _engine()
        total, maint, liq, per_pos = _run(
            eng._compute_portfolio_margin_for_asset([], spot=100_000.0, sigma=0.6)
        )
        assert (total, maint, liq) == (0.0, 0.0, 0.0)
        assert per_pos == {}

    def test_spot_zero_falls_back_to_naive_per_position_with_invariant(self):
        eng = _engine()
        positions = [
            StubPos("a", "BTC", 100_000.0, 1.0, "call", True, 500.0, 0.6),
            StubPos("b", "BTC", 100_000.0, 0.5, "put",  False, 300.0, 0.6),
        ]
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset(positions, spot=0.0, sigma=0.6)
        )
        # Naive fallback: max(entry_mark · |size|, 0.01·|size|)
        # a: max(500·1, 0.01) = 500
        # b: max(300·0.5, 0.01·0.5) = 150
        # total = 650
        assert math.isclose(total, 650.0)
        assert math.isclose(per_pos["a"], 500.0)
        assert math.isclose(per_pos["b"], 150.0)
        _sum_invariant(per_pos, total)


class TestAllLongPreservesLegacyBehavior:
    """All-long users should see exactly today's behavior: each long's
    margin_locked == entry_mark · |size|."""

    def test_single_long_call_margin_equals_premium_paid(self):
        eng = _engine()
        pos = StubPos("a", "BTC", 100_000.0, 1.0, "call", True, 1234.0, 0.6)
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset([pos], spot=100_000.0, sigma=0.6)
        )
        assert math.isclose(per_pos["a"], 1234.0)
        # SPAN of an all-long portfolio: max-loss = sum of premiums; total
        # equals the long lock.
        assert math.isclose(total, 1234.0)
        _sum_invariant(per_pos, total)

    def test_multiple_longs_sum_to_total_premium(self):
        eng = _engine()
        a = StubPos("a", "BTC", 100_000.0, 1.0, "call", True, 1000.0, 0.6)
        b = StubPos("b", "BTC", 110_000.0, 0.5, "call", True, 400.0, 0.6)
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset([a, b], spot=100_000.0, sigma=0.6)
        )
        assert math.isclose(per_pos["a"], 1000.0)
        assert math.isclose(per_pos["b"], 200.0)  # 400 · 0.5
        assert math.isclose(total, 1200.0)
        _sum_invariant(per_pos, total)


class TestSingleNakedShortRoughlyMatchesPositionMargin:
    """A user with one naked short on an asset should margin close to the
    standalone compute_position_margin number. The portfolio path drops
    the 5% notional floor (intentionally — see receiving-code-review
    discussion), so for floor-bound edge cases this can differ; we use
    a position big enough that the SPAN shocks dominate the floor either
    way."""

    def test_single_naked_short_call_matches_naked_margin(self):
        S, K, sigma, size = 100_000.0, 100_000.0, 0.6, 1.0
        eng = _engine()
        pos = StubPos("s", "BTC", K, size, "call", False, 5000.0, sigma)
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset([pos], spot=S, sigma=sigma)
        )
        naked = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=OptionType.CALL, is_long=False,
        ).initial_margin
        # Portfolio path includes vol shocks at the SPAN extremes too
        # (compute_spread_margin runs both spot grid + spot×vol shocks).
        # That can be ≥ the position's worst case, so portfolio ≥ naked.
        assert total >= naked * 0.999, (
            f"portfolio margin {total} should be at least naked {naked}"
        )
        _sum_invariant(per_pos, total)


class TestVerticalSpreadDiscountFeatureWin:
    """The whole point of this work: a defined-risk vertical should margin
    at its bounded max-loss, NOT at the sum of two naked margins."""

    def test_bull_put_spread_margins_below_naked_sum(self):
        # Bull put: long $90k put + short $100k put. Max loss = (100k-90k)
        # · size − net credit received. Bounded.
        S, sigma, size = 100_000.0, 0.6, 1.0
        long_strike, short_strike = 90_000.0, 100_000.0
        eng = _engine()

        long_put = StubPos(
            "L", "BTC", long_strike, size, "put", True, 800.0, sigma,
        )
        short_put = StubPos(
            "S", "BTC", short_strike, size, "put", False, 1500.0, sigma,
        )
        total_portfolio, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset(
                [long_put, short_put], spot=S, sigma=sigma,
            )
        )

        # Compare against summing per-leg compute_position_margin (the
        # pre-portfolio-margin behavior).
        naked_long = long_put.entry_mark * size  # 800
        naked_short = compute_position_margin(
            S=S, K=short_strike, sigma=sigma, size=size,
            option_type=OptionType.PUT, is_long=False,
        ).initial_margin
        sum_of_nakeds = naked_long + naked_short

        # Defined-risk max-loss for a bull put spread is bounded by
        # strike width × size = $10k. Portfolio margin should be
        # comfortably below the naked sum (which is dominated by the
        # naked short's SPAN shock — easily $10s of thousands).
        assert total_portfolio < sum_of_nakeds, (
            f"vertical should margin below naked sum: "
            f"portfolio={total_portfolio} naked_sum={sum_of_nakeds}"
        )
        # Sanity: discount is meaningful (>20% saving), not just 0.01%.
        assert total_portfolio < sum_of_nakeds * 0.80, (
            f"discount too small to be a real feature: "
            f"portfolio={total_portfolio} sum={sum_of_nakeds}"
        )
        _sum_invariant(per_pos, total_portfolio)

    def test_long_leg_keeps_premium_locked_value(self):
        """Per the apportionment formula, the long leg always shows its
        entry-premium-paid as margin_locked regardless of how the SPAN
        grid feels about it."""
        S, sigma, size = 100_000.0, 0.6, 1.0
        eng = _engine()
        long_put = StubPos("L", "BTC", 90_000.0, size, "put", True, 800.0, sigma)
        short_put = StubPos("S", "BTC", 100_000.0, size, "put", False, 1500.0, sigma)
        _, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset(
                [long_put, short_put], spot=S, sigma=sigma,
            )
        )
        assert math.isclose(per_pos["L"], 800.0)
        # Short carries the rest.
        assert per_pos["S"] >= 0.0


class TestMultipleShortsApportionByNakedContribution:
    """Two shorts with different risk profiles should split shorts_lock_total
    proportionally — bigger naked margin = bigger share."""

    def test_proportional_apportionment_to_naked_margins(self):
        S, sigma = 100_000.0, 0.6
        eng = _engine()
        # Two shorts at different strikes — different naked margins.
        small_short = StubPos(
            "small", "BTC", 150_000.0, 0.1, "call", False, 50.0, sigma,
        )
        big_short = StubPos(
            "big", "BTC", 100_000.0, 1.0, "call", False, 5000.0, sigma,
        )
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset(
                [small_short, big_short], spot=S, sigma=sigma,
            )
        )

        # Bigger naked margin → bigger share. Pin direction, not exact
        # ratio (apportionment ratio depends on SPAN internals).
        assert per_pos["big"] > per_pos["small"]
        _sum_invariant(per_pos, total)


class TestApportionmentSumInvariantAcrossShapes:
    """The withdrawable calculation depends on Σ margin_locked == total.
    Drift here breaks live withdrawals. Pin across many portfolio shapes."""

    @pytest.mark.parametrize("scenario", [
        # (description, positions builder fn)
        "single_long_call",
        "single_naked_short",
        "two_longs",
        "vertical_spread",
        "iron_condor",
        "long_plus_naked_short_mixed",
    ])
    def test_invariant_holds(self, scenario):
        S, sigma = 100_000.0, 0.6

        def _pos(id, K, size, opt, long, mark):
            return StubPos(id, "BTC", K, size, opt, long, mark, sigma)

        positions = {
            "single_long_call": [_pos("a", 100_000, 1.0, "call", True, 1000)],
            "single_naked_short": [_pos("a", 100_000, 1.0, "call", False, 1000)],
            "two_longs": [
                _pos("a", 100_000, 1.0, "call", True, 1000),
                _pos("b", 110_000, 0.5, "put", True, 400),
            ],
            "vertical_spread": [
                _pos("L", 90_000, 1.0, "put", True, 800),
                _pos("S", 100_000, 1.0, "put", False, 1500),
            ],
            "iron_condor": [
                _pos("LP", 80_000, 1.0, "put", True, 200),
                _pos("SP", 90_000, 1.0, "put", False, 600),
                _pos("SC", 110_000, 1.0, "call", False, 600),
                _pos("LC", 120_000, 1.0, "call", True, 200),
            ],
            "long_plus_naked_short_mixed": [
                _pos("L", 100_000, 0.5, "call", True, 1500),
                _pos("S", 120_000, 1.0, "call", False, 800),
            ],
        }[scenario]

        eng = _engine()
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset(positions, spot=S, sigma=sigma)
        )
        _sum_invariant(per_pos, total)
        # Margins are non-negative for every leg.
        for pid, m in per_pos.items():
            assert m >= 0.0, f"{scenario}: pos {pid} negative margin {m}"


class TestNoSpreadGroupingAcrossAssets:
    """Positions on different assets must NOT cross-margin against each
    other. Each (user, asset) is its own portfolio — refresh_account_state
    handles the grouping; the helper itself only sees one asset's positions."""

    def test_helper_only_sees_one_asset_at_a_time(self):
        # Sanity: documenting that the helper takes a flat positions list
        # and treats them all as one portfolio. The asset grouping is
        # the caller's job. If someone calls with mixed assets, they get
        # one giant cross-asset spread treatment — wrong but not the
        # helper's contract to enforce.
        eng = _engine()
        a = StubPos("a", "BTC", 100_000.0, 1.0, "call", True, 1000.0, 0.6)
        b = StubPos("b", "BTC", 100_000.0, 1.0, "call", True, 1000.0, 0.6)
        total, _, _, per_pos = _run(
            eng._compute_portfolio_margin_for_asset([a, b], spot=100_000.0, sigma=0.6)
        )
        _sum_invariant(per_pos, total)
