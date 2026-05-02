"""Pure cash-flow accounting math.

The canonical contract for option-position cash flow. Every caller in
options_book.py and state.py uses these functions — never inlines the math.

Conventions:
  - is_long: True for long position, False for short.
  - entry_mark / exit_mark / current_mark: mark prices.
  - size: position size (always non-negative; sign comes from is_long).
  - funding_share: portion of accumulated_funding settled at this close.
                    Positive when long-pays-short regime; signed.

Sign convention:
  - sign = +1 for long, -1 for short.
  - cash_delta is signed: positive credits user cash, negative debits.

These functions are pure: no I/O, no state, no imports from engine.*.
"""

from __future__ import annotations


def _sign(is_long: bool) -> float:
    return 1.0 if is_long else -1.0


def cash_delta_open(*, is_long: bool, entry_mark: float, size: float) -> float:
    """Cash delta on open. Long debits premium; short credits premium."""
    return -_sign(is_long) * entry_mark * size


def cash_delta_close(
    *,
    is_long: bool,
    exit_mark: float,
    size_to_close: float,
    funding_share: float,
) -> float:
    """Cash delta on close. Long receives sale proceeds; short pays buyback cost.
    Funding owed (positive for long, negative for short) is netted out.
    """
    return _sign(is_long) * exit_mark * size_to_close - funding_share


def position_value_signed(*, is_long: bool, current_mark: float, size: float) -> float:
    """Signed mark value of a position contributing to equity.
    Long contributes +mark × size (asset). Short contributes -mark × size (liability).
    """
    return _sign(is_long) * current_mark * size


def realized_pnl_for_record(
    *,
    is_long: bool,
    exit_mark: float,
    entry_mark: float,
    size_to_close: float,
    funding_share: float,
) -> float:
    """Realized P&L recorded on the position for events/UI/PnL reporting.
    Distinct from cash_delta_close: this is the trader-visible P&L (exit minus
    entry, signed by direction), used for tracking, not cash settlement.
    """
    return _sign(is_long) * (exit_mark - entry_mark) * size_to_close - funding_share
