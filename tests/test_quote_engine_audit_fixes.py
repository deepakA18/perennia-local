"""Audit-fix tests for engine/quote_engine.py:

  Item 1 — OptionQuote now exposes margin_required_long AND
            margin_required_short. order_engine._margin_per_unit picks
            the right one based on user side. Previously the long-side
            number was used for both, under-reserving short orders at
            acceptance and flipping accounts into maintenance breach
            right after fill.

  Item 2 — k_oi is no longer dead. Spread formula includes an
            OI-imbalance term derived from total absolute inventory
            across all strikes of the asset.

Behavior tests run against the real QuoteEngine (no mocks) — pure
math, no async, no DB. Source-inspection tests guard the structural
contract.
"""

from __future__ import annotations

import inspect

import pytest

from core.types import OptionType
from core.vol_surface import VolSurface
from engine.quote_engine import QuoteEngine


# ── shared fixture ──


@pytest.fixture
def quote_engine() -> QuoteEngine:
    """Real engine with default coefficients. We pin a base_spread_pct
    that's easy to reason about and disable min/max caps for tests
    that need to see the raw spread effect."""
    return QuoteEngine(
        vol_surface=VolSurface(),
        base_spread_pct=0.012,
        k_vol=0.5,
        k_inventory=0.3,
        k_oi=0.2,
        min_spread_pct=0.0,
        max_spread_pct=1.0,
    )


# ── Item 1: side-specific margins ──


class TestOptionQuoteHasSideSpecificMargins:
    """The quote object must carry both long and short margins so
    order_engine can reserve the right amount per user side."""

    def test_quote_includes_both_side_margins(self, quote_engine):
        q = quote_engine.quote(
            asset="BTC", strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL,
        )
        # Both fields exist.
        assert hasattr(q, "margin_required_long")
        assert hasattr(q, "margin_required_short")

    def test_back_compat_alias_equals_long_margin(self, quote_engine):
        """`margin_required` is now an alias for the long-side number,
        preserving the old API for existing callers (serializers etc.)."""
        q = quote_engine.quote(
            asset="BTC", strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL,
        )
        assert q.margin_required == q.margin_required_long

    def test_short_margin_is_typically_larger_than_long(self, quote_engine):
        """For an at-the-money option, SPAN-derived short margin should
        substantially exceed the long-side entry premium. The audit bug
        was specifically that order_engine reserved long-margin for
        short orders — this test pins that they ARE different so future
        regression to a single shared value is caught."""
        q = quote_engine.quote(
            asset="BTC", strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL,
        )
        assert q.margin_required_short > q.margin_required_long, (
            f"ATM short margin ({q.margin_required_short}) should exceed "
            f"long-side entry premium ({q.margin_required_long}); the "
            f"split exists precisely because they differ."
        )

    def test_zero_price_quote_returns_zero_margins(self, quote_engine):
        """Edge case: when fair value is non-positive, both margins are
        zero (the quote is unusable anyway)."""
        # Force a degenerate price by querying with strike >> spot.
        q = quote_engine.quote(
            asset="BTC", strike=10_000_000.0, spot=100.0,
            option_type=OptionType.CALL,
        )
        if q.mid <= 0:
            assert q.margin_required_long == 0.0
            assert q.margin_required_short == 0.0
            assert q.margin_required == 0.0


class TestOrderEngineMarginPerUnitPicksRightSide:
    """The bug site: order_engine._margin_per_unit must use
    margin_required_short for shorts, not the long-side number."""

    def test_long_uses_long_margin(self):
        """For longs, _margin_per_unit returns max(margin_required_long,
        execution_price). The execution-price floor is the entry premium
        the user actually pays."""
        from engine.order_engine import OrderEngine

        engine = OrderEngine.__new__(OrderEngine)

        class _Q:
            margin_required_long = 50.0
            margin_required_short = 200.0
            margin_required = 50.0

        # execution_price=80 > margin_long=50 → returns 80 (premium floor).
        result = engine._margin_per_unit(
            is_long=True, quote=_Q(), execution_price=80.0,
        )
        assert result == 80.0

    def test_short_uses_short_margin_not_long(self):
        """The audit bug: shorts were using the long-side number
        (50.0). This test pins that shorts now use the short-side number
        (200.0)."""
        from engine.order_engine import OrderEngine

        engine = OrderEngine.__new__(OrderEngine)

        class _Q:
            margin_required_long = 50.0
            margin_required_short = 200.0
            margin_required = 50.0

        result = engine._margin_per_unit(
            is_long=False, quote=_Q(), execution_price=80.0,
        )
        assert result == 200.0, (
            f"Short orders must reserve margin_required_short (200.0), "
            f"not margin_required_long (50.0). Got {result}."
        )

    def test_short_does_not_apply_execution_price_floor(self):
        """Long has a max(margin, execution_price) floor because they
        can't pay less than the premium. Shorts don't have that floor —
        their margin is risk-derived (SPAN), not capital-tied."""
        from engine.order_engine import OrderEngine

        engine = OrderEngine.__new__(OrderEngine)

        class _Q:
            margin_required_long = 50.0
            margin_required_short = 100.0
            margin_required = 50.0

        # Even with high execution_price, short returns the SPAN margin.
        result = engine._margin_per_unit(
            is_long=False, quote=_Q(), execution_price=500.0,
        )
        assert result == 100.0

    def test_back_compat_fallback_for_old_quote_objects(self):
        """If a quote-like object lacks the new fields (test fakes
        from before the audit), _margin_per_unit falls back to the
        back-compat margin_required — preserves prior behavior. New
        fakes should populate both fields."""
        from engine.order_engine import OrderEngine

        engine = OrderEngine.__new__(OrderEngine)

        class _OldQ:
            margin_required = 60.0  # only the old field

        # Long: max(60, 100) = 100.
        assert engine._margin_per_unit(True, _OldQ(), 100.0) == 100.0
        # Short: 60 (falls back to margin_required since margin_required_short missing).
        assert engine._margin_per_unit(False, _OldQ(), 100.0) == 60.0


# ── Item 2: OI-imbalance term in spread ──


class TestOiImbalanceWidensSpread:
    """k_oi is now wired into _compute_spread. Spread widens with
    asset-wide absolute inventory, capped at _OI_IMBALANCE_CAP."""

    def test_zero_inventory_no_oi_widening(self, quote_engine):
        """Baseline: empty inventory means no OI-imbalance contribution."""
        # First spread with no inventory.
        spread_empty = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )

        # Now add inventory at a different asset — shouldn't affect BTC's spread.
        quote_engine.update_inventory("ETH", 3000.0, "call", 25.0)
        spread_after_eth = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        assert spread_after_eth == spread_empty, (
            "OI imbalance must be asset-scoped — ETH inventory should "
            "not widen BTC quotes."
        )

    def test_asset_inventory_widens_spread(self, quote_engine):
        """Adding inventory on the same asset (any strike, any side)
        widens the spread via the k_oi term."""
        spread_empty = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )

        # Add inventory on a DIFFERENT strike of the same asset — k_oi
        # is asset-wide, so it should still widen the K=100k quote.
        quote_engine.update_inventory("BTC", 110_000.0, "call", 5.0)
        spread_with_inventory = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        assert spread_with_inventory > spread_empty

    def test_oi_imbalance_caps_at_threshold(self, quote_engine):
        """Inventory beyond _OI_IMBALANCE_CAP doesn't widen further.
        Prevents pathologically wide spreads on very large books."""
        # Saturate the cap.
        quote_engine.update_inventory(
            "BTC", 100_000.0, "call", quote_engine._OI_IMBALANCE_CAP,
        )
        spread_at_cap = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )

        # Push way beyond cap.
        quote_engine.update_inventory(
            "BTC", 100_000.0, "call", quote_engine._OI_IMBALANCE_CAP * 100,
        )
        spread_beyond = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        assert spread_beyond == pytest.approx(spread_at_cap), (
            "Spread must saturate at OI_IMBALANCE_CAP to avoid "
            "pathological widening on huge books."
        )

    def test_signed_inventory_widens_either_direction(self, quote_engine):
        """k_oi reflects |imbalance| — a -10 inventory should widen the
        spread the same as +10 (absolute risk, not directional)."""
        quote_engine.update_inventory("BTC", 100_000.0, "call", 10.0)
        spread_positive = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )

        # Reset and try negative.
        quote_engine._inventory.clear()
        quote_engine.update_inventory("BTC", 100_000.0, "call", -10.0)
        spread_negative = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        assert spread_positive == pytest.approx(spread_negative)

    def test_inventory_summed_across_strikes_and_types(self, quote_engine):
        """k_oi pulls from EVERY (strike, option_type) for the asset.
        10 contracts at one strike + 5 at another should widen more
        than 10 alone."""
        quote_engine.update_inventory("BTC", 100_000.0, "call", 10.0)
        spread_one_strike = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )

        quote_engine.update_inventory("BTC", 110_000.0, "put", 5.0)
        spread_two_strikes = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        assert spread_two_strikes > spread_one_strike


# ── Source contracts ──


class TestSpreadFormulaContracts:
    def test_spread_formula_includes_all_four_terms(self):
        """spread_pct = base × (1 + vol_adj + inv_adj + oi_adj) + otm_adj.
        All four adjustments must appear in the source."""
        src = inspect.getsource(QuoteEngine._compute_spread)
        for adj in ("vol_adj", "inv_adj", "oi_adj", "otm_adj"):
            assert adj in src, f"_compute_spread must reference {adj}"

    def test_oi_term_uses_k_oi(self):
        """k_oi must actually be used (not just defined). After the
        per-asset config refactor, k_oi is read from the resolved
        config (`cfg.k_oi`) rather than instance attribute."""
        src = inspect.getsource(QuoteEngine._compute_spread)
        assert "k_oi" in src

    def test_quote_computes_both_margins(self):
        """quote() must compute margin twice — once each side."""
        src = inspect.getsource(QuoteEngine.quote)
        # Two compute_position_margin calls.
        assert src.count("compute_position_margin") == 2
        assert "is_long=True" in src
        assert "is_long=False" in src
