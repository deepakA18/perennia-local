# Long-Premium-Not-Debited Fix — Design

**Date:** 2026-05-02
**Status:** Approved (awaiting plan)
**Bug ref:** Critical #2 from 2026-04-30 internal audit

## Problem

`engine/options_book.py::open_position` does not move cash on open. For a long, `cash_balance` is unchanged and `margin_locked = entry × size` is set instead — treating the premium as locked margin rather than spent cash. For a short, the premium received is never credited to `cash_balance`. Net effect by side:

- **Long users**: phantom cash. The `entry × size` they "should have paid" still sits in their account; the equity formula `cash + (mark − entry) × size` happens to net to the right number on close, so they only see the bug in intermediate state.
- **Short users**: stuck premium. Premium they should have received on open is missing from `cash_balance`. Withdrawable is `entry × size` lower than it should be for the lifetime of the position.
- **Protocol books**: no counterparty ledger. The protocol implicitly takes the other side of every option but has no place tracking it. (This part is acknowledged but **not fixed in this spec** — see Out of Scope.)

The bug doesn't violate cash conservation in net (open + close cash flow nets to the same number under both the buggy and correct models), but it produces wrong intermediate state. Two compounding issues for longs: (1) `margin_locked` is set from `entry_mark` not the current mark, so it never updates as the position revalues — `withdrawable` drifts away from cash as marks move; (2) since cash is never debited, `(mark − entry) × size` in the equity formula has to compensate, but the compensation is correct only at close, not during the position's life.

## Blast radius

- All long position open events: `cash_balance` not debited; `margin_locked` set to `entry × size` and never re-marked as the position revalues.
- All short position open events: `cash_balance` not credited; user can't withdraw premium received.
- `account_equity()` formula is internally consistent with the buggy open (the `(mark − entry)` term compensates), but the consistency is the bug — once we fix open, the formula becomes wrong by `entry × size` per position.
- Liquidation thresholds, risk-state transitions, and `validate_new_position` all read through `account_equity` indirectly. They become slightly mis-calibrated under the buggy model (mostly conservative for shorts, mostly silent for longs because the long premium-as-margin happens to dominate).

## Out of scope

- Counterparty ledger (insurance fund / vault accounting for protocol's option book). Audit description "Protocol's vault is permanently short the premium" is acknowledged as a *consequence* of the user-side bug; building a counterparty ledger is a much larger spec and is deferred.
- Per-period funding settlement to cash. Funding still accrues per-position (`accumulated_funding` on the position) and pays out at close.
- DB migration for in-flight positions. Hackathon prototype; assumed empty/test DB.
- New `AccountEvent` types for premium flows. YAGNI for this spec.
- All other bugs from the 2026-04-30 audit (#3, #4, #5, all H-rated).

## Solution

### Approach

**Approach 2 from brainstorm: extend the existing atomic state helpers to take a cash delta.** The atomic helpers (`create_position_atomic`, `close_position_atomic_full`, `partial_close_position_atomic`) already wrap a single SQL transaction with version-checked position + cash mutations. Add a `cash_delta` parameter where missing; rename the close helpers' `realized_pnl` parameter to `cash_delta` to clarify semantics. The atomicity guarantee carries over for free.

### Cash-flow contract

Two invariants this contract must satisfy:

**Invariant A (lifetime conservation):**
```
cash_change(open) + cash_change(close) = sign × (exit − entry) × size − accumulated_funding
```

**Invariant B (open is wealth-neutral):**
```
equity_after_open = equity_before_open
```

**Open:**

| | Long | Short |
| --- | --- | --- |
| `cash_delta` | `−entry_mark × size` | `+entry_mark × size` |
| `margin_locked` (stored) | `current_mark × size` (= `entry × size` at open instant) | `SPAN_initial` (unchanged) |
| Pre-open check | `withdrawable ≥ entry × size` | `withdrawable ≥ SPAN_initial` |

The pre-open check passes through `validate_new_position(margin_required=...)` exactly as today — for a long, `margin_required = entry × size` (the cash they need to spend); for a short, `margin_required = SPAN_initial`. **`validate_new_position` itself is unchanged.** What changes is what happens *after* the check passes: long gets a cash debit + `current_mark × size` margin_locked (which equals the cash debit at open instant); short gets a cash credit + SPAN margin_locked.

**Why `margin_locked = current_mark × size` for long, not 0?** Conceptually, after paying the premium, the long has zero *risk* margin (max additional loss is 0). But `margin_locked` in this codebase has *capital-tied* semantics — it represents the equity locked behind a position and unavailable for new positions or withdrawal. For a long, the capital tied up is the position's current market value: closing at mark would return that much cash. Setting `margin_locked = 0` would let the user withdraw unrealized gains and open new positions using their unrealized gains as buying power, with no atomic "close to free cash" step in between. Setting `margin_locked = current_mark × size` keeps `validate_new_position` unchanged and gives the right withdrawable invariant.

**Close (full or partial):**
```
cash_delta              = sign × exit_mark × size_to_close − funding_share
realized_pnl_for_record = sign × (exit_mark − entry_mark) × size_to_close − funding_share
```

`cash_delta` is what hits `cash_balance`. `realized_pnl_for_record` is what gets recorded on the closed position's `realized_pnl` column for events/UI/PnL reporting. They differ by `sign × entry × size` — exactly the offset to the open's `cash_delta`, which is why Invariant A holds.

**Direct verification of Invariant A:**
```
cash_change(open)  = −sign × entry × size
cash_change(close) =  sign × exit × size − funding_share
sum                =  sign × (exit − entry) × size − funding_share  ✓
```

**Direct verification of Invariant B (after the equity formula change below):**
```
Δequity_on_open = Δcash + Δ(sign × mark × size)
                = (−sign × entry × size) + (sign × entry × size)   [mark = entry at open instant]
                = 0  ✓
```

### Equity formula change

Current `account_equity` adds `unrealized = sign × (current_mark − entry_mark) × size`. After the fix, `entry × size` is taken from cash on open, so the `(mark − entry)` term double-counts. New formula:

```python
position_value = sign * pos.current_mark * pos.size      # signed mark value
net = position_value - pos.accumulated_funding
return account.cash_balance + sum(net)
```

That is: `equity = cash + Σ sign × mark × size − Σ accumulated_funding`.

**Sanity check (long, $1000 cash, entry=$50, size=1, no funding):**

| Scenario | Cash | Σ sign·mark·size | Equity | margin_locked | withdrawable |
| --- | --- | --- | --- | --- | --- |
| Pre-open | $1000 | $0 | $1000 | $0 | $1000 |
| Just opened, mark=$50 | $950 | +$50 | $1000 (B ✓) | $50 | $950 (= cash ✓) |
| Mark moves to $80 | $950 | +$80 | $1030 | $80 | $950 (= cash ✓) |
| Close at $80 | $1030 | $0 | $1030 | $0 | $1030 |
| Mark drops to $0, holds | $950 | $0 | $950 (max loss ✓) | $0 | $950 (= cash ✓) |

**Sanity check (short, $1000 cash, entry=$50, size=1, SPAN=$20, no funding):**

| Scenario | Cash | Σ sign·mark·size | Equity | margin_locked | withdrawable |
| --- | --- | --- | --- | --- | --- |
| Pre-open | $1000 | $0 | $1000 | $0 | $1000 |
| Just opened, mark=$50 | $1050 | −$50 | $1000 (B ✓) | $20 | $980 |
| Mark drops to $20 | $1050 | −$20 | $1030 | $10 (lower SPAN) | $1020 |
| Close at $20 | $1030 | $0 | $1030 | $0 | $1030 |

Funding term is unchanged (`accumulated_funding` is signed and we still subtract it from equity).

### `_current_margin_requirement` change

For long: return `current_mark × size` (was: `entry_mark × size`). Tracks the position's current market value as marks move. This is a real fix to a second sub-bug: the existing code uses `entry_mark` and never updates `margin_locked` as marks change, so `withdrawable` is wrong whenever the mark deviates from entry.
For short: SPAN logic unchanged.

**API change.** The function currently takes `entry_mark` and uses it for the long branch. We rename the parameter to `mark` (semantically "the mark to use for margin"). Callers pass:
- `open_position`: pass the just-computed `entry_mark` (which equals the current mark at the open instant).
- `update_marks`: pass the just-computed `price` (the new current mark) — *not* `pos.entry_mark`. This is the line that fixes the never-updates sub-bug.

### Withdrawable invariant

For an account holding only longs, `withdrawable` collapses to `cash_balance − accumulated_funding − order_margin`. Direct substitution:
```
equity         = cash + Σ_long (mark × size) − Σ funding
margin_locked  = Σ_long (mark × size)                          [longs only]
withdrawable   = equity − margin_locked − order_margin
               = cash − Σ funding − order_margin               ✓
```

For a mixed account:
```
withdrawable = cash − Σ_short (mark × size) − Σ_short SPAN − Σ funding − order_margin
```

Reading: a short position locks `mark × size + SPAN` of the user's free cash (cost to buy back the short + risk buffer); a long position locks zero free cash (already paid for, gains crystallize on close). This matches what the SPAN-margin model intends.

### File-by-file change list

**`engine/state.py`** (modify):
- `create_position_atomic(data, account_version, cash_delta)` — add `cash_delta: float` parameter; in the same transaction apply `cash_balance += cash_delta`.
- `close_position_atomic_full(...)` — rename `realized_pnl` → `cash_delta` for the cash credit. Persisted `realized_pnl` column on the position keeps using the existing `total_realized_pnl` parameter.
- `partial_close_position_atomic(...)` — same treatment.
- `account_equity(user)` — change formula to `cash + Σ sign × mark × size − Σ accumulated_funding`.

**`engine/options_book.py`** (modify):
- `open_position` — compute `cash_delta = -sign × entry_mark × size`; pass to `create_position_atomic`.
- `close_position` (full close path) — compute `cash_delta = sign × exit_mark × size − funding_share`; pass to `close_position_atomic_full` alongside the (display-only) `realized_pnl`.
- `close_position` (partial close path) — same for `partial_close_position_atomic`.
- `_current_margin_requirement` — for long, return `current_mark × size` (was: `entry_mark × size`); rename param `entry_mark` to `mark` (semantically: the mark to use for margin). Update `update_marks` call site to pass the just-computed `price` instead of `pos.entry_mark`.

**`tests/`** (per cascade triage; no new test files):
- New test classes added inline to existing files: `TestPremiumCashFlowInvariants`, `TestPremiumCashFlowScenarios`, `TestPositionLifecycleCash`, `TestPremiumCashFlowProperties`.

**Out-of-scope files (must remain unchanged):**
- `core/margin.py`, `core/everlasting.py`, `core/black_scholes.py` — math layer.
- `engine/funding_engine.py` — funding still accrues per-position.
- `engine/risk_engine.py` — uses equity/margin abstractly; reads through after the formula change.
- `engine/hedge_engine.py` — operates on perp Greeks, not cash flow.
- DB schema — no migrations.

## Verification harness

This bug doesn't have a math oracle. Verification is via **invariant tests** + **scenario tests** + **end-to-end cycle tests** + **property tests**. No reference impl needed.

### A) Invariant tests (`TestPremiumCashFlowInvariants`)

Direct assertion of the two invariants from the contract.

**A1. Lifetime cash conservation.** For a parametric grid:
- option_type ∈ {CALL, PUT}
- direction ∈ {LONG, SHORT}
- entry/exit deltas spanning ITM/ATM/OTM (mark up, unchanged, down, to zero) — 4 trajectories
- accumulated_funding ∈ {0, +5, −3}
- close mode ∈ {full, partial-50%, partial-30%}

Total: 2 × 2 × 4 × 3 × 3 = **144 cases**.

Each asserts `cash_after − cash_before == sign × (exit − entry) × size_closed − accumulated_funding_settled` to within `1e-9`.

**A2. Equity invariance on open.** `equity_after_open == equity_before_open` to within `1e-9`. Parametrized on option_type × direction × entry — 2 × 2 × 4 = **16 cases**.

**A3. Equity invariance on close.** `equity_after_close == equity_before_close` to within `1e-9` (closing at current mark just crystallizes; equity unchanged). Same parametrization as A2.

### B) Scenario tests (`TestPremiumCashFlowScenarios`)

Concrete trader narratives. Each test reads like a runbook entry; useful for cascade-triage debugging.

| Test | Scenario | Asserts |
| --- | --- | --- |
| `test_long_call_atm_to_zero` | $1000 cash → long ATM call entry=$50, mark drops to $0, close. | Final cash = $950, realized_pnl_recorded = -$50, equity = $950. |
| `test_long_call_atm_doubles` | Same but mark $50 → $100. | Final cash = $1050, realized_pnl_recorded = +$50. |
| `test_short_put_premium_received` | $1000 cash → short put entry=$30, mark unchanged at $30, close. | Cash $1030 after open, $1000 after close. realized_pnl_recorded = 0. Withdrawable mid-position = equity − SPAN = $1000 − SPAN. |
| `test_partial_close_long` | $1000 cash → open long size=2 entry=$50; mark moves to $80; close 1 unit at $80. | Cash flow: −$100 (open) → +$80 (close 1) = net −$20. Position remaining: size=1, entry_mark=$50, current_mark=$80, margin_locked=$80. realized_pnl_recorded = $30 for the closed unit. Equity unchanged across the close (still $1060 = pre-close $1060). |
| `test_long_premium_blocks_other_premium` | $100 cash. Open long entry=$80, then try another long entry=$80. | First succeeds (cash → $20). Second rejected (insufficient cash for premium). |
| `test_funding_settles_on_close` | Long, accumulated_funding=$5, close at unchanged mark. | Cash delta = entry_paid_back − $5 = -$5. |

### C) End-to-end cycle tests (`TestPositionLifecycleCash`)

Atomicity tests using existing test fixtures.

- `test_atomic_open_failure_reverts_cash` — simulate `create_position_atomic` failure (stale account_version). Assert `cash_balance` unchanged.
- `test_atomic_close_failure_keeps_position` — simulate close failure. Assert position still open and cash unchanged.
- `test_concurrent_opens_only_one_succeeds` — two simultaneous open attempts on same account_version → version-check rejects one, cash for rejected attempt not debited.

### D) Property tests (`TestPremiumCashFlowProperties`)

- **Wealth conservation across multi-position portfolio:** open N positions (mix long/short, various strikes), assert `cash + Σ sign × mark × size = initial_cash + Σ realized_funding` ignoring open mark drift. Books balance.
- **Sign symmetry:** opening a long + opening an offsetting short at the same mark produces zero net cash flow (ignoring SPAN margin difference). User pays $X for long, receives $X for short → cash unchanged net.

### What we explicitly don't test

- Numeric tolerance grid (it's exact arithmetic; `1e-9` or tighter throughout).
- Vault/insurance-fund accounting (deferred — not in this spec).
- Per-period funding cash settlement (funding still pays at close).

## Cascade triage protocol

After the production fix, run `pytest`, classify each failure into one of three buckets — same protocol as bug #1 with one addition.

**Bucket 1 — test baked in old buggy cash/equity/margin value.** Replace expected number with one derived from the new contract above (Cash-flow contract). For cash: from `cash_delta` formula. For equity: from new equity formula. For long `margin_locked`: `current_mark × size` (was `entry × size` and never re-marked).

**Bucket 2 — test asserted a property that should still hold but doesn't.** Investigate. Likely candidates: any test that assumed `cash_balance` is unchanged on open (true under buggy code, false under new model), or that asserted `margin_locked` for a long stays at entry forever (true under buggy code — never re-marked — false under new model where it tracks current_mark).

**Bucket 3 — test surfaces a real downstream bug.** Most likely surface area: anything in `engine/risk_engine.py` using equity/margin in a non-obvious way — maintenance margin checks that previously used the buggy equity formula and happened to land in the right band. Log to spec Findings, do **not** fix in this spec.

**Discipline:** new expected numbers come *only* from the new contract on paper, never from running the production code we just wrote.

**`AccountState.equity` DB column.** Cascade may surface places that *write* to that column. If a writer recomputes equity using the old formula, update the writer (it's part of the fix surface, since `account_equity()` is canonical). If a writer just snapshots `account_equity()` output, no change needed.

**Stopping condition:** all tests green; any Bucket-3 findings logged in Findings.

**Excluded from cascade (no assertions to update):**
- `scripts/demo_scenario.py`, `scripts/seed_testnet.py`
- Integration tests under `tests/integration/` (currently all skipped)

## Findings (filled during execution)

### Cascade triage (2026-05-02)

**Result: clean.** Suite ran 1129 passed (= 1035 baseline from bug #1 + 94 new accounting unit tests), 18 skipped, 0 failed at every checkpoint during Tasks 2–6 — including the final post-Task-6 run with all production changes landed. No Bucket-1, Bucket-2, or Bucket-3 work.

**Reinforces bug #1's meta-finding.** A change that:
- alters `cash_balance` semantics on every `open_position` call,
- alters `cash_balance` semantics on every `close_position` call,
- changes the `account_equity` formula across the board, and
- changes the `_current_margin_requirement` long-branch semantic + adds a fresh-mark update path

…shipped through the suite without a single assertion failing. The pre-existing test suite is **systematically too permissive for value-changing bugs**. The deferred follow-up "audit `core/black_scholes.py` correctness" should generalize: any pure-math or accounting module needs reference-impl-derived (or invariant-derived) value tests, not just shape tests. The `engine/accounting.py` test pattern from this spec (94 cases pinning Invariants A and B) is the template.

## Deferred follow-ups

1. **Counterparty ledger (insurance fund / vault accounting).** Build a real ledger entry for the protocol's option book so the implicit counterparty stops being implicit. Requires schema work and is its own brainstorm.
2. **Per-period funding cash settlement.** Currently funding accrues on the position and settles only on close. Settling per-period would distribute cash flow more smoothly and reduce close-time blow-ups. Separate spec.
3. **`AccountEvent` types for premium flows.** Auditability improvement: emit `options_premium_paid` and `options_premium_received` events on open. YAGNI for the bug fix; nice for the next time someone has to debug user-visible cash flow.
4. **Bug #3 (GBM simulator)** and remaining audit items.

## Constraints honored

- Do not commit anything (per user instruction).
- One bug at a time — bugs #3–#5 and all H-rated items are explicitly out of scope.
- Approach 2 chosen (extend existing atomic helpers; no new abstractions; no full ledger system).
