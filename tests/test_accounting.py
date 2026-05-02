"""Pure-function tests for engine/accounting.py — the cash-flow contract."""

import math

import pytest

from engine.accounting import (
    cash_delta_close,
    cash_delta_open,
    position_value_signed,
    realized_pnl_for_record,
)


class TestCashDeltaOpen:
    def test_long_debits_premium(self):
        # Long pays entry × size on open: cash_delta is negative.
        assert cash_delta_open(is_long=True, entry_mark=50.0, size=2.0) == -100.0

    def test_short_credits_premium(self):
        # Short receives entry × size on open: cash_delta is positive.
        assert cash_delta_open(is_long=False, entry_mark=30.0, size=1.0) == 30.0

    def test_zero_size(self):
        assert cash_delta_open(is_long=True, entry_mark=50.0, size=0.0) == 0.0

    def test_fractional_size(self):
        assert math.isclose(
            cash_delta_open(is_long=True, entry_mark=97000.0, size=0.001),
            -97.0,
            abs_tol=1e-12,
        )


class TestCashDeltaClose:
    def test_long_credits_exit_minus_funding(self):
        # Long: cash_delta = +exit × size − funding.
        assert cash_delta_close(
            is_long=True, exit_mark=80.0, size_to_close=1.0, funding_share=5.0
        ) == 75.0

    def test_short_debits_exit_minus_funding(self):
        # Short: cash_delta = -exit × size − funding (funding negative for short).
        assert cash_delta_close(
            is_long=False, exit_mark=80.0, size_to_close=1.0, funding_share=-3.0
        ) == -77.0  # = -80 - (-3) = -77

    def test_zero_funding(self):
        assert cash_delta_close(
            is_long=True, exit_mark=50.0, size_to_close=2.0, funding_share=0.0
        ) == 100.0


class TestPositionValueSigned:
    def test_long_positive(self):
        assert position_value_signed(is_long=True, current_mark=80.0, size=1.0) == 80.0

    def test_short_negative(self):
        assert position_value_signed(is_long=False, current_mark=80.0, size=1.0) == -80.0

    def test_zero_mark(self):
        assert position_value_signed(is_long=True, current_mark=0.0, size=1.0) == 0.0


class TestRealizedPnlForRecord:
    def test_long_profit(self):
        # Long: exit > entry → positive PnL.
        assert realized_pnl_for_record(
            is_long=True, exit_mark=80.0, entry_mark=50.0,
            size_to_close=1.0, funding_share=0.0,
        ) == 30.0

    def test_long_loss(self):
        assert realized_pnl_for_record(
            is_long=True, exit_mark=20.0, entry_mark=50.0,
            size_to_close=1.0, funding_share=0.0,
        ) == -30.0

    def test_short_profit(self):
        # Short: exit < entry → positive PnL.
        assert realized_pnl_for_record(
            is_long=False, exit_mark=20.0, entry_mark=50.0,
            size_to_close=1.0, funding_share=0.0,
        ) == 30.0

    def test_funding_subtracts(self):
        assert realized_pnl_for_record(
            is_long=True, exit_mark=80.0, entry_mark=50.0,
            size_to_close=1.0, funding_share=5.0,
        ) == 25.0


class TestInvariantA_LifetimeCashConservation:
    """For any position, sum of cash deltas over open and close equals
    realized P&L (for full close) or the proportional realized P&L (for partial)."""

    @pytest.mark.parametrize("is_long", [True, False])
    @pytest.mark.parametrize("entry,exit_mark", [
        (50.0, 50.0),   # unchanged
        (50.0, 80.0),   # ITM long / OTM short
        (50.0, 20.0),   # OTM long / ITM short
        (50.0, 0.0),    # to zero
    ])
    @pytest.mark.parametrize("funding_share", [0.0, 5.0, -3.0])
    @pytest.mark.parametrize("close_fraction", [1.0, 0.5, 0.3])
    def test_lifetime_cash_equals_realized_pnl(
        self, is_long, entry, exit_mark, funding_share, close_fraction,
    ):
        size = 2.0
        size_to_close = size * close_fraction
        # On partial close, funding_share scales with close_fraction
        funding_settled = funding_share * close_fraction

        delta_open = cash_delta_open(
            is_long=is_long, entry_mark=entry, size=size_to_close,
        )
        delta_close = cash_delta_close(
            is_long=is_long, exit_mark=exit_mark,
            size_to_close=size_to_close, funding_share=funding_settled,
        )
        realized = realized_pnl_for_record(
            is_long=is_long, exit_mark=exit_mark, entry_mark=entry,
            size_to_close=size_to_close, funding_share=funding_settled,
        )
        assert math.isclose(delta_open + delta_close, realized, abs_tol=1e-9), (
            f"is_long={is_long} entry={entry} exit={exit_mark} "
            f"funding={funding_settled} close_frac={close_fraction}: "
            f"open+close={delta_open + delta_close} != realized={realized}"
        )


class TestInvariantB_OpenIsWealthNeutral:
    """Equity at open instant equals pre-open equity:
    Δcash + Δ(sign × mark × size) = 0  when mark = entry."""

    @pytest.mark.parametrize("is_long", [True, False])
    @pytest.mark.parametrize("entry", [10.0, 50.0, 100.0, 1000.0])
    def test_open_is_wealth_neutral(self, is_long, entry):
        size = 1.5
        delta_cash = cash_delta_open(is_long=is_long, entry_mark=entry, size=size)
        # At open instant, current_mark = entry_mark.
        delta_position_value = position_value_signed(
            is_long=is_long, current_mark=entry, size=size,
        )
        assert math.isclose(delta_cash + delta_position_value, 0.0, abs_tol=1e-9)
