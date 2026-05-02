# Long-Premium-Not-Debited Fix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the cash-flow accounting on option open/close so the user actually pays for long premiums and receives short premiums. Update the equity formula and `margin_locked` semantics for longs accordingly. Verify with invariant tests against a pure-function math module.

**Architecture:** Extend the existing atomic state helpers (`create_position_atomic`, `close_position_atomic_full`, `partial_close_position_atomic`) to take a `cash_delta` parameter — same SQL transaction, version-checked, atomic. The math (cash deltas, position value, recorded realized P&L) is extracted into a small pure module `engine/accounting.py` so it can be unit-tested exhaustively without a database. Equity formula changes in `account_equity`. `margin_locked` for longs changes from "entry × size, never updated" to "current_mark × size, updated on every mark".

**Tech Stack:** Python 3.11, pytest, async SQLAlchemy → PostgreSQL. Test command: `make test` (= `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v`).

**Spec:** [docs/superpowers/specs/2026-05-02-premium-cash-flow-fix-design.md](../specs/2026-05-02-premium-cash-flow-fix-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits. Each task ends with a checkpoint that verifies state without committing.

**Testing strategy note:** The codebase has no DB-backed unit-test fixtures (the only DB tests are the live integration tests under `tests/integration/`, gated by `RUN_INTEGRATION_TESTS=1`). Building a DB test fixture is out of scope for this spec. Instead: extract the cash-flow math into pure functions (Task 1) and test those exhaustively. The state-helper plumbing (Tasks 2, 5, 7) is verified by inspection + the existing skipped integration test. This is the same pattern the codebase already uses for state-touching code.

---

## File Structure

| File | Action | Responsibility |
| --- | --- | --- |
| `engine/accounting.py` | **Create** | Pure functions for cash-flow math: `cash_delta_open`, `cash_delta_close`, `position_value_signed`, `realized_pnl_for_record`. No imports from state, no I/O. The canonical contract for the cash-flow rules. |
| `tests/test_accounting.py` | **Create** | Exhaustive unit tests for the four pure functions. Covers Invariant A (lifetime conservation), Invariant B (open is wealth-neutral), and the parametrized 144-case grid from the spec. |
| `engine/state.py` | **Modify** | Add `cash_delta` parameter to the three atomic helpers; update `account_equity` formula. |
| `engine/options_book.py` | **Modify** | Wire pure functions into `open_position` and `close_position` (full + partial); fix `_current_margin_requirement` to use current_mark; fix `update_marks` call site. |

Cascade triage may also touch `tests/test_*.py` for any caller that asserts old cash/equity/margin numbers, but no failures are expected (per bug #1's cascade result, the existing test suite is shape-based).

---

## Task 1: Pure-function accounting math

**Files:**
- Create: `engine/accounting.py`
- Create: `tests/test_accounting.py`

This task lays down the canonical contract as four pure functions and proves them correct by exhaustive testing. Every later task that needs a cash delta or position value imports from here — no inline arithmetic, single source of truth.

- [ ] **Step 1: Write failing tests for `cash_delta_open`**

Create `tests/test_accounting.py`:

```python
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
```

- [ ] **Step 2: Run, expect ImportError**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_accounting.py -v 2>&1 | tail -10`
Expected: FAIL — `ModuleNotFoundError: No module named 'engine.accounting'`.

- [ ] **Step 3: Create `engine/accounting.py` with all four functions**

Create `engine/accounting.py`:

```python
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
```

- [ ] **Step 4: Run, expect first test class green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_accounting.py::TestCashDeltaOpen -v 2>&1 | tail -10`
Expected: PASS — all 4 tests in `TestCashDeltaOpen`.

- [ ] **Step 5: Append the remaining test classes to `tests/test_accounting.py`**

Append:

```python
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
```

- [ ] **Step 6: Add invariant tests (cash conservation + wealth conservation)**

Append:

```python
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
```

- [ ] **Step 7: Run, expect all green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_accounting.py -v 2>&1 | tail -30`
Expected: All tests PASS. Total ≈ 14 base tests + 72 parametrized A + 8 parametrized B = ~94 cases, all green.

- [ ] **Step 8: Checkpoint**

```bash
git status --short
```
Expected: two new untracked files (`engine/accounting.py`, `tests/test_accounting.py`). **Do not commit.**

---

## Task 2: Extend `create_position_atomic` with `cash_delta`

**Files:**
- Modify: `engine/state.py:118-135` (the `create_position_atomic` function).

The function currently takes `(data, account_version)` and only version-checks the account. Extend it to also apply a cash delta in the same transaction. This is the foundation for cash debit on open (Task 3).

- [ ] **Step 1: Read the current implementation to verify position**

Run: `sed -n '110,140p' engine/state.py`
Expected output: the `create_position_atomic` function as currently written, with the comment "Bug #15 fix: re-read account for version check".

- [ ] **Step 2: Replace `create_position_atomic` with the cash-aware version**

Edit `engine/state.py`. Replace the existing function body:

```python
async def create_position_atomic(
    data: dict[str, Any],
    account_version: int,
    cash_delta: float = 0.0,
) -> OptionPosition:
    """Create position with account version check. Apply cash_delta to account
    in the same transaction (negative = debit, positive = credit).

    cash_delta defaults to 0.0 to preserve back-compat for any caller that
    doesn't yet pass it; the production caller in options_book.py will be
    updated in Task 3 to pass the correct value.
    """
    async with await _get_session() as session:
        async with session.begin():
            # Version-checked account update + cash mutation in one statement
            result = await session.execute(
                update(AccountState)
                .where(AccountState.user == data["user"], AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if result.rowcount == 0:
                raise StaleStateError("AccountState", data["user"])

            pos = OptionPosition(**data)
            session.add(pos)
        await session.refresh(pos)
        return pos
```

- [ ] **Step 3: Verify nothing in the suite is broken yet**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as before this task. The new parameter has a default of `0.0`, so existing callers (which pass no `cash_delta`) keep their old behavior.

- [ ] **Step 4: Checkpoint**

```bash
git status --short
git diff --stat engine/state.py
```
Expected: `engine/state.py` modified. **Do not commit.**

---

## Task 3: Wire cash debit/credit on open in `open_position`

**Files:**
- Modify: `engine/options_book.py:84-206` (the `open_position` function), specifically lines around 134-156 where `create_position_atomic` is called.

Compute `cash_delta` via the pure function and pass to the atomic helper. After this task, opening a long debits cash; opening a short credits cash.

- [ ] **Step 1: Add the import**

Edit `engine/options_book.py`. Add to the imports near the top (after the existing `from core.everlasting import ...`):

```python
from engine.accounting import cash_delta_open
```

- [ ] **Step 2: Update the `create_position_atomic` call in `open_position`**

Find the call site in `open_position` (around line 136-156). Modify to pass `cash_delta`:

```python
        # Cash flow on open: long debits premium, short credits premium.
        cash_delta = cash_delta_open(
            is_long=is_long, entry_mark=entry_mark, size=size,
        )

        # Create position atomically with account version check
        # Prevents concurrent opens from both passing margin validation
        pos = await state.create_position_atomic(
            {
                "user": user,
                "asset": asset,
                "strike": strike,
                "option_type": option_type,
                "is_long": is_long,
                "size": size,
                "entry_mark": entry_mark,
                "entry_spot": spot,
                "entry_iv": sigma,
                "current_mark": fair_mark,
                "current_spot": spot,
                "margin_locked": margin_required,
                "delta": greeks.delta,
                "gamma": greeks.gamma,
                "theta": greeks.theta,
                "vega": greeks.vega,
            },
            account.version,
            cash_delta=cash_delta,
        )
```

(The only diff is the new `cash_delta = …` line and the new `cash_delta=cash_delta` argument on the `create_position_atomic` call.)

- [ ] **Step 3: Verify nothing breaks**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as before. Existing tests don't assert on `cash_balance` after open (per spec investigation), so no regressions.

- [ ] **Step 4: Checkpoint**

```bash
git diff --stat engine/options_book.py
```
Expected: `engine/options_book.py` modified.  **Do not commit.**

---

## Task 4: Equity formula change in `account_equity`

**Files:**
- Modify: `engine/state.py:427-438` (the `account_equity` function).

Replace `(current_mark − entry_mark)` mark-to-market with `current_mark` directly. The user's entry cost is now in cash, so equity is `cash + Σ position_value − Σ funding`.

- [ ] **Step 1: Replace `account_equity`**

Edit `engine/state.py`. Replace the existing function:

```python
async def account_equity(user: str) -> float:
    """Total equity = cash_balance + Σ sign × current_mark × size − Σ accumulated_funding.

    After the bug-#2 fix, entry premium is debited/credited at open (in cash_balance),
    so the position-value contribution to equity is the signed mark value, not the
    mark-to-market gain.
    """
    from engine.accounting import position_value_signed

    account = await get_account(user)
    if not account:
        return 0.0
    positions = await get_open_positions(user=user)
    open_contribution = 0.0
    for pos in positions:
        value = position_value_signed(
            is_long=pos.is_long, current_mark=pos.current_mark, size=pos.size,
        )
        open_contribution += value - pos.accumulated_funding
    return account.cash_balance + open_contribution
```

- [ ] **Step 2: Verify suite still green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same count of passes. (Existing tests don't assert specific equity values.)

- [ ] **Step 3: Checkpoint**

```bash
git diff --stat engine/state.py
```
Expected: `engine/state.py` modified. **Do not commit.**

---

## Task 5: Update `_current_margin_requirement` and `update_marks` call site

**Files:**
- Modify: `engine/options_book.py` — `_current_margin_requirement` (around line 65-80) and `update_marks` (around lines 395-400 — the call site that passes `pos.entry_mark`).

For long, return `current_mark × size` (was: `entry_mark × size`). Rename the parameter from `entry_mark` to `mark` (semantic change: "the mark to use for margin"). Fix `update_marks` to pass the just-computed `price`, not `pos.entry_mark`.

- [ ] **Step 1: Replace `_current_margin_requirement`**

Edit `engine/options_book.py`. Replace the function:

```python
    def _current_margin_requirement(
        self, *, is_long: bool, mark: float, size: float,
        strike: float, option_type: str, spot: float, sigma: float,
    ) -> float:
        """Capital-tied margin for a position.

        Long: current_mark × size — capital embedded in the position. Updates
              as the mark moves (unlike the buggy pre-fix version which used
              entry_mark and never re-marked).
        Short: SPAN-derived initial margin (unchanged).
        """
        if is_long:
            return max(mark * abs(size), 0.0)
        return compute_position_margin(
            S=spot,
            K=strike,
            sigma=sigma,
            size=size,
            option_type=OptionType(option_type),
            is_long=is_long,
            r=self.r,
            f=self.f,
        ).initial_margin
```

- [ ] **Step 2: Update the `open_position` call site to pass `mark=entry_mark`**

In `open_position`, find the call to `_current_margin_requirement` (or wherever the result feeds into `margin_required`). Currently around line 106-110, it goes through `compute_position_margin`. The `_current_margin_requirement` helper isn't used in open_position directly — only `compute_position_margin` is, then `margin_required = max(margin_required, entry_mark * abs(size))`.

Edit the open path. Replace the line:

```python
        margin_required = margin_result.initial_margin
        if is_long:
            margin_required = max(margin_required, entry_mark * abs(size))
```

with:

```python
        margin_required = margin_result.initial_margin
        if is_long:
            # Capital-tied: equal to current value of the long position. At open
            # instant current_mark == entry_mark; update_marks re-margins later.
            margin_required = max(margin_required, entry_mark * abs(size))
```

(No actual code change — the line is the same — but this comment clarifies that `entry_mark` here equals the current mark at the open instant. The functional change comes in update_marks below.)

- [ ] **Step 3: Update the `update_marks` call site**

Find `update_marks` in `engine/options_book.py` (around line 377). Locate the call:

```python
                new_margin = self._current_margin_requirement(
                    is_long=pos.is_long, entry_mark=pos.entry_mark,
                    size=pos.size, strike=pos.strike, option_type=pos.option_type,
                    spot=spot, sigma=sigma,
                )
```

Replace with (note: `entry_mark=pos.entry_mark` becomes `mark=price`):

```python
                new_margin = self._current_margin_requirement(
                    is_long=pos.is_long, mark=price,
                    size=pos.size, strike=pos.strike, option_type=pos.option_type,
                    spot=spot, sigma=sigma,
                )
```

This is the line that fixes the never-updates sub-bug — `price` is the just-computed current mark from `everlasting_price_and_greeks(...)` a few lines above.

- [ ] **Step 4: Search for any other callers of `_current_margin_requirement`**

Run: `grep -n "_current_margin_requirement" engine/options_book.py`
Expected: occurrences in (a) the function definition, (b) `open_position` (ah, actually the open path uses `compute_position_margin`, not `_current_margin_requirement`), (c) `update_marks`, and (d) `close_position`'s partial-close path (which calls `_current_margin_requirement` with `entry_mark=fresh_pos.entry_mark`).

If there's a call in the partial-close path (around line 300-308), update it to pass `mark=` (the just-computed `repriced` value, which is the current mark for the remaining position):

```python
                new_margin = self._current_margin_requirement(
                    is_long=fresh_pos.is_long,
                    mark=repriced,            # was: entry_mark=fresh_pos.entry_mark
                    size=remaining_size,
                    strike=fresh_pos.strike,
                    option_type=fresh_pos.option_type,
                    spot=spot,
                    sigma=effective_sigma,
                )
```

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as before. The signature change (`entry_mark=` → `mark=`) is in the call sites we just edited, so no caller is now passing the old keyword.

If you see `TypeError: _current_margin_requirement() got an unexpected keyword argument 'entry_mark'`: there's a caller somewhere we missed. Re-grep and update.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat engine/options_book.py
```
**Do not commit.**

---

## Task 6: Cash flow on close — full and partial

**Files:**
- Modify: `engine/state.py` — `close_position_atomic_full` (around line 183-223) and `partial_close_position_atomic` (around line 226-258).
- Modify: `engine/options_book.py` — `close_position`, both the full-close and partial-close branches inside `_close_attempt`.

Change the cash credit on close from `cash += realized_pnl` to `cash += cash_delta`, where `cash_delta` is the full sale proceeds (not the P&L). Persisted `realized_pnl` on the position keeps its current value (display-only).

- [ ] **Step 1: Replace `close_position_atomic_full`**

Edit `engine/state.py`. Replace the existing function:

```python
async def close_position_atomic_full(
    position_id: str,
    expected_version: int,
    user: str,
    account_version: int,
    cash_delta: float,
    total_realized_pnl: float,
    liquidated: bool,
) -> None:
    """Atomically close position and apply cash_delta in a single transaction.

    cash_delta = sign × exit_mark × size − funding_share  (the cash that hits
    the user's balance — full sale proceeds for long, full buyback cost for
    short, less funding owed).

    total_realized_pnl is the P&L number recorded on the position.realized_pnl
    column for events/UI/PnL reporting (= sign × (exit − entry) × size − funding).
    These two numbers differ by sign × entry × size, which exactly offsets the
    open-time cash debit/credit.
    """
    async with await _get_session() as session:
        async with session.begin():
            # Version-checked position close
            result = await session.execute(
                update(OptionPosition)
                .where(
                    OptionPosition.id == position_id,
                    OptionPosition.version == expected_version,
                    OptionPosition.status == PositionStatus.OPEN,
                )
                .values(
                    status=PositionStatus.LIQUIDATED if liquidated else PositionStatus.CLOSED,
                    closed_at=datetime.utcnow(),
                    realized_pnl=total_realized_pnl,
                    version=OptionPosition.version + 1,
                )
            )
            if result.rowcount == 0:
                raise StaleStateError("OptionPosition", position_id)

            # Version-checked cash credit using the new cash_delta semantic
            acc_result = await session.execute(
                update(AccountState)
                .where(AccountState.user == user, AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if acc_result.rowcount == 0:
                raise StaleStateError("AccountState", user)
```

- [ ] **Step 2: Replace `partial_close_position_atomic`**

Edit `engine/state.py`. Replace:

```python
async def partial_close_position_atomic(
    position_id: str,
    expected_version: int,
    user: str,
    account_version: int,
    cash_delta: float,
    position_update: dict[str, Any],
) -> None:
    """Atomically update position and apply cash_delta for partial close.

    cash_delta semantics: sign × exit_mark × size_closed − funding_share.
    The position_update dict still records the new size, accumulated_funding,
    realized_pnl (cumulative on the position), current_spot, current_mark,
    margin_locked.
    """
    async with await _get_session() as session:
        async with session.begin():
            result = await session.execute(
                update(OptionPosition)
                .where(
                    OptionPosition.id == position_id,
                    OptionPosition.version == expected_version,
                    OptionPosition.status == PositionStatus.OPEN,
                )
                .values(**position_update, version=OptionPosition.version + 1)
            )
            if result.rowcount == 0:
                raise StaleStateError("OptionPosition", position_id)

            acc_result = await session.execute(
                update(AccountState)
                .where(AccountState.user == user, AccountState.version == account_version)
                .values(
                    cash_balance=AccountState.cash_balance + cash_delta,
                    version=AccountState.version + 1,
                )
            )
            if acc_result.rowcount == 0:
                raise StaleStateError("AccountState", user)
```

- [ ] **Step 3: Update `close_position` in `engine/options_book.py` — add the import**

Add to the imports at the top of `engine/options_book.py` (after `cash_delta_open`):

```python
from engine.accounting import cash_delta_close, cash_delta_open, realized_pnl_for_record
```

- [ ] **Step 4: Update the full-close branch**

Find the full-close branch in `_close_attempt` (around line 274-287). The current code passes `realized_pnl` to `close_position_atomic_full`. Change to pass `cash_delta` and a separately-computed `total_realized_pnl`:

```python
            # Compute cash flow and recorded P&L using the canonical contract.
            cash_delta = cash_delta_close(
                is_long=fresh_pos.is_long, exit_mark=exit_mark,
                size_to_close=size_to_close, funding_share=funding_share,
            )
            realized_pnl = realized_pnl_for_record(
                is_long=fresh_pos.is_long, exit_mark=exit_mark,
                entry_mark=fresh_pos.entry_mark,
                size_to_close=size_to_close, funding_share=funding_share,
            )
            mark_pnl = sign * (exit_mark - fresh_pos.entry_mark) * size_to_close
            margin_before = fresh_pos.margin_locked

            if size_to_close >= current_size - 1e-10:
                # Full close -- atomic
                total_realized = fresh_pos.realized_pnl + realized_pnl
                await state.close_position_atomic_full(
                    position_id,
                    fresh_pos.version,
                    fresh_pos.user,
                    fresh_account.version,
                    cash_delta,            # was: realized_pnl
                    total_realized,
                    liquidated,
                )
                margin_released = margin_before
                remaining_size = 0.0
            else:
                # Partial close -- atomic
                ...
```

(The existing block already computes `mark_pnl` and `realized_pnl` inline — those existing lines should be **deleted** in favor of the function calls above. The `sign` variable used elsewhere in `_close_attempt` is still computed earlier in the function and remains.)

- [ ] **Step 5: Update the partial-close branch**

In the same `_close_attempt`, the partial-close `else:` branch (around line 288-324). Update the `partial_close_position_atomic` call:

```python
            else:
                # Partial close -- atomic
                remaining_size = max(0.0, current_size - size_to_close)

                repriced = everlasting_price(
                    S=spot,
                    K=fresh_pos.strike,
                    sigma=effective_sigma,
                    r=self.r,
                    f=self.f,
                    option_type=OptionType(fresh_pos.option_type),
                )
                new_margin = self._current_margin_requirement(
                    is_long=fresh_pos.is_long,
                    mark=repriced,
                    size=remaining_size,
                    strike=fresh_pos.strike,
                    option_type=fresh_pos.option_type,
                    spot=spot,
                    sigma=effective_sigma,
                )

                await state.partial_close_position_atomic(
                    position_id,
                    fresh_pos.version,
                    fresh_pos.user,
                    fresh_account.version,
                    cash_delta,            # was: realized_pnl
                    {
                        "size": remaining_size,
                        "accumulated_funding": fresh_pos.accumulated_funding - funding_share,
                        "realized_pnl": fresh_pos.realized_pnl + realized_pnl,
                        "current_spot": spot,
                        "current_mark": repriced,
                        "margin_locked": new_margin,
                    },
                )
                margin_released = max(0.0, margin_before - new_margin)
```

- [ ] **Step 6: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -10`
Expected: same green count as before the task (1035 passed, 18 skipped from the bug #1 baseline). Any new failures here mean an existing test asserted a specific cash/equity value — handle in Task 7 cascade triage.

- [ ] **Step 7: Checkpoint**

```bash
git status --short
git diff --stat
```
**Do not commit.**

---

## Task 7: Cascade triage

**Files:**
- Modify (as needed): any test file that fails after the fixes in Tasks 2-6.
- Modify: `docs/superpowers/specs/2026-05-02-premium-cash-flow-fix-design.md` (append to Findings).

Same protocol as bug #1's cascade. Run full suite, classify, fix Bucket 1 with reference-derived numbers, log Bucket 3.

- [ ] **Step 1: Run full suite, capture output**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ -v 2>&1 | tee /tmp/cascade2.log | tail -80`

Read `/tmp/cascade2.log` end-to-end. List every FAILED test with file:line and assertion.

- [ ] **Step 2: Classify each failure into Bucket 1, 2, or 3**

For each failure:
- **Bucket 1:** test asserted a specific cash/equity/margin number derived from the buggy formula. Compute the new correct value using the pure functions in `engine/accounting.py`, replace the expected number.
- **Bucket 2:** test asserted a property — likely candidate is "cash unchanged on open" (true under buggy, false under fix) or "margin_locked stays at entry forever" (true under buggy, false under fix). If a property test fails, the property changed; update the test to assert the new (correct) property.
- **Bucket 3:** test surfaces a real downstream bug previously masked. Do **not** fix the downstream bug. Log to Findings, adjust the test minimally with `# TODO bug-queue: <description>`.

- [ ] **Step 3: Fix Bucket 1 failures**

For each Bucket 1 failure: derive the new expected value from `engine/accounting.py` functions or the new equity formula. Substitute. Critically: do NOT just run production and copy whatever it prints.

Example pattern (illustrative — actual failures may not exist):
```python
# OLD (buggy expected):
# assert account.cash_balance == 1000.0  # cash unchanged after open

# NEW: cash debited by entry × size
expected_cash = 1000.0 + cash_delta_open(is_long=True, entry_mark=50.0, size=1.0)
assert account.cash_balance == expected_cash  # 950.0
```

If a test was checking *shape* (cash > 0, margin_locked >= 0), keep the shape assertion; don't introduce numeric coupling.

- [ ] **Step 4: Investigate Bucket 2 failures**

If any Bucket 2 failures surface: read both the test and the production carefully. Either the property genuinely no longer holds (update the test to the new property), or a production bug was introduced (fix it).

- [ ] **Step 5: Log Bucket 3 findings**

For each Bucket 3 failure, append an entry to the `Findings` section of `docs/superpowers/specs/2026-05-02-premium-cash-flow-fix-design.md`:

```markdown
### F1 — [short description]
- **File:** `path/to/file.py:line`
- **Surfaced by:** `tests/test_x.py::test_y`
- **Description:** [What the test now reveals about real downstream behavior — not the test's old assertion.]
- **Action taken in this spec:** Adjusted test minimally with comment `# TODO bug-queue: <description>`.
- **Recommended next:** New brainstorm + spec for [bug area].
```

- [ ] **Step 6: Re-run full suite — confirm GREEN**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -10`
Expected: all tests pass.

If still red: return to Step 2.

- [ ] **Step 7: Note if cascade is empty**

If no failures surfaced in Step 1 (very plausible given bug #1's experience), append to Findings:

```markdown
### Cascade triage (2026-05-02)

**Result: clean.** Full suite ran <N> passed, 18 skipped, 0 failed after the production fix. No Bucket-1, Bucket-2, or Bucket-3 work. Reinforces the bug-#1 meta-finding: the existing test suite is shape-based and lets value-changing bugs through silently.
```

- [ ] **Step 8: Checkpoint**

```bash
git status --short
git diff --stat
```
**Do not commit.**

---

## Task 8: Final verification report

**Files:**
- None modified in this task.

End-to-end sanity check before handoff.

- [ ] **Step 1: Re-run the full test suite cleanly**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: all green.

- [ ] **Step 2: Sanity-check the new contract in a one-shot**

Run:
```bash
PYTHONPATH=. uv run --python 3.11 python -c "
from engine.accounting import (
    cash_delta_open, cash_delta_close, position_value_signed, realized_pnl_for_record,
)

# Long opens at \$50, closes at \$80, no funding.
size = 1.0
entry, exit_mark = 50.0, 80.0
funding = 0.0

open_delta = cash_delta_open(is_long=True, entry_mark=entry, size=size)
close_delta = cash_delta_close(is_long=True, exit_mark=exit_mark, size_to_close=size, funding_share=funding)
realized = realized_pnl_for_record(is_long=True, exit_mark=exit_mark, entry_mark=entry, size_to_close=size, funding_share=funding)

print(f'Long open:  cash_delta = \${open_delta:+.2f}')
print(f'Long close: cash_delta = \${close_delta:+.2f}')
print(f'Lifetime:   {open_delta + close_delta:+.2f} (should equal realized P&L: \${realized:+.2f})')
print(f'Position value at mark=\$80: \${position_value_signed(is_long=True, current_mark=80.0, size=1.0):.2f}')
"
```

Expected output:
```
Long open:  cash_delta = $-50.00
Long close: cash_delta = $+80.00
Lifetime:   +30.00 (should equal realized P&L: $+30.00)
Position value at mark=$80: $80.00
```

- [ ] **Step 3: Print final summary**

Output to the user (manually, in chat):
- Number of new tests added (the `engine/accounting` test classes).
- Number of cascade-triage edits, by bucket (likely 0 across the board).
- Number of Findings logged (likely 1 — the cascade-clean meta-finding).
- Final test-suite status (X passed, Y skipped).
- Reminder: nothing committed; user must commit when ready.

---

## Self-Review

**Spec coverage:** Each spec section maps to a task —
- Cash-flow contract (Section 2 of spec) → Task 1 (pure-function module + invariant tests).
- `create_position_atomic` change → Task 2.
- Cash debit/credit on open → Task 3.
- Equity formula change → Task 4.
- `_current_margin_requirement` change + update_marks call site → Task 5.
- Cash flow on close (full + partial) → Task 6.
- Cascade triage protocol → Task 7.
- Findings section → Task 7.
- Deferred follow-ups → noted in spec (out of scope for plan).

**Placeholder scan:** No "TBD" / "TODO" / "fill in details" placeholders. The Bucket-3 example uses `TODO bug-queue:` as a real tracking marker (not a placeholder). The cascade-triage example values are illustrative because actual failures depend on what surfaces; the steps explain how to derive the new values from the pure functions.

**Type consistency:** `cash_delta_open`, `cash_delta_close`, `position_value_signed`, `realized_pnl_for_record` — all keyword-only by design, used consistently across Tasks 1, 3, 4, 6. `_current_margin_requirement` parameter rename: `entry_mark` → `mark` consistent in Task 5 (definition + 2 call sites).

**No-commit constraint:** All step-N "Commit" patterns from the skill template have been replaced with "Step N: Checkpoint" verifying state without committing. Final-state ownership is the user's.
