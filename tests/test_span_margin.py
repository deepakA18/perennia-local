"""Tests for the widened SPAN grid and strike-aware floor in core/margin.py."""

import pytest

from core.margin import SPOT_SHOCKS, compute_position_margin
from core.types import OptionType


class TestSpotShocksGrid:
    """The grid must include the audit-prescribed ±50% extreme."""

    def test_includes_plus_50_percent(self):
        assert 0.50 in SPOT_SHOCKS

    def test_includes_minus_50_percent(self):
        assert -0.50 in SPOT_SHOCKS

    def test_includes_zero(self):
        # Pure vol-shock scenarios (no spot move) must remain.
        assert 0.0 in SPOT_SHOCKS

    def test_symmetric_around_zero(self):
        positives = sorted(s for s in SPOT_SHOCKS if s > 0)
        negatives = sorted((-s for s in SPOT_SHOCKS if s < 0), reverse=False)
        assert positives == negatives

    def test_sorted_no_duplicates(self):
        assert SPOT_SHOCKS == sorted(set(SPOT_SHOCKS))


class TestStrikeAwareFloor:
    """The 5% floor scales with max(S, K), not S alone."""

    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_floor_uses_strike_when_strike_above_spot(self, option_type):
        """Short ITM put / OTM call where K > S → floor scales with K."""
        S = 100_000.0
        K = 150_000.0  # K = 1.5 * S
        size = 1.0
        sigma = 0.001  # very low sigma → SPAN scenarios produce ~0 loss for far-from-K strikes
        # so the FLOOR will be the binding constraint.
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        # New floor = 0.05 * max(S, K) * size = 0.05 * 150_000 = 7500.
        # Old floor = 0.05 * S * size = 5000.
        # Margin should be at least 7500 (i.e., new floor binding) — and not 5000.
        assert result.initial_margin >= 7500.0 - 1e-6, (
            f"Floor should scale with K=$150k, got margin={result.initial_margin}"
        )

    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_floor_uses_spot_when_spot_above_strike(self, option_type):
        """Short ITM call / OTM put where K < S → floor stays at 0.05*S."""
        S = 100_000.0
        K = 50_000.0  # K = 0.5 * S
        size = 1.0
        sigma = 0.001
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        # New floor = 0.05 * max(S, K) * size = 0.05 * 100_000 = 5000.
        # SPAN may produce more, but floor minimum is 5000.
        assert result.initial_margin >= 5000.0 - 1e-6


class TestWidenedGridProducesMeaningfulMargin:
    """The widened grid (with -50% spot shock) should produce a meaningful
    SPAN-derived margin for previously-floor-bound positions."""

    def test_short_otm_put_captured_by_minus50_shock(self):
        """A short put at K = 0.8*S, σ=0.6: with the OLD ±20% grid the worst
        case was -20% spot → put ATM at ~$172. With the NEW ±50% grid the
        -50% shock pushes the put DEEP ITM (intrinsic ≈ K - S' = $30k), and
        the SPAN scenario produces a margin order-of-magnitude larger than
        the floor.
        """
        S = 100_000.0
        K = 80_000.0  # OTM but close enough that -50% pushes deep ITM
        size = 1.0
        sigma = 0.6
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=OptionType.PUT, is_long=False,
        )
        # At S'=50k, K=80k: put intrinsic = $30k. Adding time-value, total
        # loss ≈ $30k+. Margin should be MUCH larger than the old $5k floor.
        # Conservative threshold: at least $20k (well clear of any floor).
        assert result.initial_margin > 20_000.0, (
            f"Widened grid should produce meaningful margin for K=$80k, "
            f"got {result.initial_margin}"
        )
        # And the worst scenario should reference one of the wide shocks.
        # Grid was expanded to ±80% to cover crypto tail events (e.g. FTX
        # intraday -57% to -70%); any shock at -30% or beyond is acceptable.
        assert any(
            f"spot:{pct}" in result.worst_scenario
            for pct in ("-30%", "-40%", "-50%", "-60%", "-80%")
        )

    def test_worst_scenario_label_can_use_extreme_shocks(self):
        """For a short put far OTM the worst case is a deep spot crash —
        with the ±80% grid the worst scenario should be one of the deep shocks."""
        S = 100_000.0
        K = 50_000.0
        size = 1.0
        sigma = 0.6
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=OptionType.PUT, is_long=False,
        )
        assert any(
            f"spot:{pct}" in result.worst_scenario
            for pct in ("-30%", "-40%", "-50%", "-60%", "-80%")
        )


class TestMonotonicityVsOldBehavior:
    """Hand-computed values: new SPAN+floor should never produce LESS margin
    than the old SPAN+floor for the same inputs.

    We can't directly compare against old code without keeping it around, but
    we can pin the new behavior at known points and assert it's at least the
    old floor (5% of notional with old definition).
    """

    @pytest.mark.parametrize("S", [10.0, 100.0, 100_000.0])
    @pytest.mark.parametrize("k_ratio", [0.3, 0.5, 1.0, 1.5, 2.0])
    @pytest.mark.parametrize("option_type", [OptionType.CALL, OptionType.PUT])
    def test_margin_at_least_old_floor(self, S, k_ratio, option_type):
        K = S * k_ratio
        size = 1.0
        sigma = 0.6
        result = compute_position_margin(
            S=S, K=K, sigma=sigma, size=size,
            option_type=option_type, is_long=False,
        )
        old_floor = 0.05 * S * size  # = 0.05 * notional
        assert result.initial_margin >= old_floor - 1e-6
