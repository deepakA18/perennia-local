"""H-Batch A: math safety / input validation fixes (H1, H2, H3, H12)."""

import math
from datetime import datetime, timedelta, timezone

import pytest

from core.black_scholes import bs_greeks, bs_price, implied_vol
from core.everlasting import funding_rate
from core.types import OptionType


class TestFundingRateCap:
    def test_within_cap_passes_through(self):
        # mark - payoff small relative to K; raw rate < cap.
        S, K = 100_000.0, 100_000.0
        mark = 100.0  # ATM with tiny time-value
        # Raw rate = 100/24 ≈ 4.17. Cap = 0.005 × 100_000 = 500. Within.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, mark / 24.0, abs_tol=1e-9)

    def test_extreme_high_mark_capped_to_positive(self):
        # mark poisoned absurdly high → rate clamped to +cap.
        S, K = 100_000.0, 100_000.0
        mark = 1_000_000.0  # poisoned
        # Cap = 0.005 × 100_000 = 500. Raw = 41_667. Should clamp to 500.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, 500.0, abs_tol=1e-9)

    def test_extreme_low_mark_capped_to_negative(self):
        # mark below payoff (rare; happens with TWAP lag).
        S, K = 100_000.0, 50_000.0  # ITM call, intrinsic = 50_000
        mark = 0.0  # impossible — payoff > mark
        # Raw = (0 - 50_000)/24 ≈ -2_083. Cap = 0.005 × 50_000 = 250. Clamp to -250.
        rate = funding_rate(mark=mark, S=S, K=K, option_type=OptionType.CALL)
        assert math.isclose(rate, -250.0, abs_tol=1e-9)

    def test_cap_scales_with_strike(self):
        # K=10 (e.g., HYPE). Cap = 0.005 × 10 = 0.05.
        rate = funding_rate(mark=100.0, S=10.0, K=10.0, option_type=OptionType.CALL)
        assert math.isclose(rate, 0.05, abs_tol=1e-9)

    def test_env_var_override(self, monkeypatch):
        # MAX_FUNDING_RATE_BPS_PER_HOUR=10 → cap = 0.001 × K = 100 for K=100k.
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "10")
        rate = funding_rate(mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL)
        assert math.isclose(rate, 100.0, abs_tol=1e-9)

    def test_invalid_env_var_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "not-a-number")
        rate = funding_rate(mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL)
        # Default 50 bps → cap = 0.005 × 100_000 = 500.
        assert math.isclose(rate, 500.0, abs_tol=1e-9)


class TestBlackScholesInputValidation:
    def test_bs_price_zero_strike_returns_zero(self):
        # K=0 would crash log(S/K) — must be guarded.
        result = bs_price(S=100.0, K=0.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_zero_spot_returns_zero(self):
        result = bs_price(S=0.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_negative_spot_returns_zero(self):
        result = bs_price(S=-1.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_negative_strike_returns_zero(self):
        result = bs_price(S=100.0, K=-1.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result == 0.0

    def test_bs_price_tiny_sigma_uses_deterministic_branch(self):
        # σ=1e-200 is positive but underflow city; must take the zero-vol branch.
        result = bs_price(S=110.0, K=100.0, T=1.0, sigma=1e-200, option_type=OptionType.CALL)
        # Zero-vol call: max(S - K*exp(-rT), 0) = max(110 - 100, 0) = 10.0
        assert math.isclose(result, 10.0, abs_tol=1e-9)

    def test_bs_price_tiny_T_uses_intrinsic(self):
        # T just below MIN_T = 1e-12.
        result = bs_price(S=110.0, K=100.0, T=1e-15, sigma=0.5, option_type=OptionType.CALL)
        assert math.isclose(result, 10.0, abs_tol=1e-9)  # intrinsic for ITM call

    def test_bs_greeks_invalid_inputs_return_zero_greeks(self):
        # K=0 must not crash; should return zero greeks.
        result = bs_greeks(S=100.0, K=0.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result.delta == 0.0
        assert result.gamma == 0.0
        assert result.theta == 0.0
        assert result.vega == 0.0
        assert result.rho == 0.0

    def test_bs_greeks_zero_spot_returns_zero_greeks(self):
        result = bs_greeks(S=0.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert result.delta == 0.0
        assert result.gamma == 0.0

    def test_bs_price_normal_inputs_unchanged(self):
        # Sanity: ATM call with normal inputs still produces sensible value.
        result = bs_price(S=100.0, K=100.0, T=1.0, sigma=0.5, option_type=OptionType.CALL)
        assert 18.0 < result < 22.0  # rough BS ATM call value


class TestIVBisectionConvergence:
    def test_returns_iv_for_in_bounds_target(self):
        # Generate a price using known IV, then invert.
        S, K, T, r = 100.0, 100.0, 1.0, 0.0
        true_iv = 0.5
        price = bs_price(S, K, T, true_iv, r, OptionType.CALL)
        result = implied_vol(price, S, K, T, r, OptionType.CALL)
        assert result is not None
        assert math.isclose(result, true_iv, abs_tol=1e-4)

    def test_returns_none_when_price_is_below_intrinsic(self):
        # Price below intrinsic violates no-arb → unrecoverable.
        S, K, T = 110.0, 100.0, 1.0
        intrinsic_val = 10.0
        result = implied_vol(intrinsic_val - 1.0, S, K, T, 0.0, OptionType.CALL)
        assert result is None

    def test_returns_none_when_price_above_no_arb_upper_bound(self):
        # Call price > spot is impossible.
        S, K, T = 100.0, 100.0, 1.0
        result = implied_vol(S * 1.01, S, K, T, 0.0, OptionType.CALL)
        assert result is None

    def test_handles_iv_near_lower_bound(self):
        # Very tiny IV (in [1e-4, 0.001] range, was outside old bounds).
        S, K, T, r = 100.0, 100.0, 1.0, 0.0
        true_iv = 5e-4  # 0.05% vol — captured by widened lower bound
        price = bs_price(S, K, T, true_iv, r, OptionType.CALL)
        result = implied_vol(price, S, K, T, r, OptionType.CALL)
        # Either returns a valid IV near true_iv OR None (if price < tol of zero-vol).
        # Don't strictly require exact recovery — just don't return junk like 5.0.
        if result is not None:
            assert result < 0.01

    def test_does_not_silently_return_boundary_when_no_convergence(self):
        # Price > S violates no-arb upper bound for a call → must return None.
        S, K, T = 100.0, 100.0, 1.0
        result = implied_vol(price=S * 2.0, S=S, K=K, T=T, r=0.0, option_type=OptionType.CALL)
        assert result is None


class TestNextUtcMidnight:
    """The _next_utc_midnight helper must handle month-end days without
    crashing. The original code did `now.replace(day=now.day + 1)` which
    raises ValueError for day=32 etc."""

    def test_normal_day_returns_next_day(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 5, 15, 12, 30, 45, tzinfo=timezone.utc)

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        # Naive datetime — the DB columns are TIMESTAMP WITHOUT TIME ZONE,
        # so passing tz-aware would raise asyncpg DataError on insert.
        assert result == datetime(2026, 5, 16, 0, 0, 0)
        assert result.tzinfo is None

    def test_january_31_rolls_to_february(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 1, 31, 23, 59, 0, tzinfo=timezone.utc)

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        # Pre-fix: would raise ValueError(day=32).
        result = oe._next_utc_midnight()
        assert result == datetime(2026, 2, 1, 0, 0, 0)
        assert result.tzinfo is None

    def test_february_28_non_leap_year_rolls_to_march(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 2, 28, 12, 0, 0, tzinfo=timezone.utc)

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2026, 3, 1, 0, 0, 0)
        assert result.tzinfo is None

    def test_february_29_leap_year_rolls_to_march(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2024, 2, 29, 12, 0, 0, tzinfo=timezone.utc)  # 2024 is leap

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2024, 3, 1, 0, 0, 0)
        assert result.tzinfo is None

    def test_december_31_rolls_to_next_year(self, monkeypatch):
        from engine import order_engine as oe
        fixed = datetime(2026, 12, 31, 23, 0, 0, tzinfo=timezone.utc)

        class FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed
        monkeypatch.setattr(oe, "datetime", FakeDatetime)

        result = oe._next_utc_midnight()
        assert result == datetime(2027, 1, 1, 0, 0, 0)
        assert result.tzinfo is None
