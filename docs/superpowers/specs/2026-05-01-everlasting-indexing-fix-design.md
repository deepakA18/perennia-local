# Everlasting Option Indexing Fix — Design

**Date:** 2026-05-01
**Status:** Approved (awaiting plan)
**Bug ref:** Critical #1 from 2026-04-30 internal audit

## Problem

`core/everlasting.py` implements the Paradigm everlasting-options series with the loop variable starting at 0:

```python
for n in range(n_terms):
    weight = 0.5 ** (n + 1)
    T = n * f          # n=0 ⇒ T=0
    value += weight * bs_price(S, K, T, sigma, r, option_type)
```

When `n=0`, `T=0` and `bs_price` returns pure intrinsic. The first weight (0.5) lands on a zero-time-value term, so half of the geometric sum's mass is allocated to a position with no time value. Every everlasting price and Greek is roughly half its correct value.

The Paradigm formula is:

> P_∞ = Σ_{n=1}^{∞} (1/2)^n · BS(S, K, σ, r, T = n·f)

The bug exists in three functions (`everlasting_price`, `everlasting_greeks`, `everlasting_price_and_greeks`) because the indexing logic is duplicated three times. The module docstring (line 6) also states the wrong formula, so the bug is "internally consistent" — code matches comment matches no external truth.

## Blast radius

- All quotes from `engine/quote_engine.py` (which calls `everlasting_price_and_greeks`).
- All position margin from `core/margin.py` (uses `everlasting_price` for entry premium and SPAN scenario shocks).
- All position Greeks recorded in `engine/options_book.py` and consumed by `engine/hedge_engine.py`.
- All funding payments via the mark feeding `funding_rate(mark, …)` in `core/everlasting.py`.

## Out of scope

- Bug #2 (premium not debited) — separate spec.
- Bugs #3–#5 and all "high" findings — separate specs.
- Hard-coded numeric reference values from Paradigm/Everstrike papers (deferred — see Deferred Follow-ups).
- Audit of `core/black_scholes.py` correctness — deferred (see Deferred Follow-ups).

## Solution

### Production change (Approach C)

Single file: `core/everlasting.py`.

Extract the term iterator:

```python
def _terms(f: float, n_terms: int) -> Iterator[tuple[float, float]]:
    """
    Yield (weight, T) pairs for the Paradigm everlasting series:
        P_∞ = Σ_{n=1}^{N} (1/2)^n · BS(T = n·f)
    n iterates 1..n_terms. T is always strictly positive.
    """
    for n in range(1, n_terms + 1):
        yield 0.5 ** n, n * f
```

Rewrite the three callers to consume `_terms`:

- `everlasting_price`: sum of `w * bs_price(S, K, T, σ, r, type)` over the iterator.
- `everlasting_greeks`: accumulate weighted Greeks in a `Greeks` aggregate.
- `everlasting_price_and_greeks`: single-pass accumulation of both.

Update the module docstring (line 6) to state `Σ_{n=1}^{N} (1/2)^n · V_BS(S, K, σ, r, T=n·f)` matching the helper.

### Why this shape

1. **`T` is always > 0.** The buggy `T=0 ⇒ intrinsic-only` branch in `bs_price` is structurally unreachable from this code path. Eliminating the bug at the topology level, not by changing a number.
2. **Indexing matches the paper.** A reader checking the code against Paradigm's formula sees a 1:1 correspondence (`for n in range(1, N+1)`, `weight = 0.5**n`, `T = n*f`).
3. **Single source of truth.** The three callers cannot desync on indexing again — the loop logic exists once.

### `equivalent_dte` is unchanged

`equivalent_dte` returns `2 * f * 365.0`, derived from `E[T] = Σ_{n=1}^∞ n·(1/2)^n · f = 2f`. This expected value uses the *correct* (post-fix) indexing, so the heuristic was always consistent with the paper, not with the buggy code. We add a test that pins this property.

## Verification harness

### A) Hand-derived exact tests (`TestEverlastingHandDerivedExact`)

- **N=1, 2, 3 exact equality**: `everlasting_price(..., n_terms=N)` must equal the literal sum `0.5·BS(f) + 0.25·BS(2f) + …` to within `1e-12`.
- **σ→0 limit** (with r=0): for any T, `bs_price(σ=0, r=0)` returns `max(S-K, 0)` = intrinsic. Production must equal `intrinsic · (1 - 0.5^n_terms)` to within `1e-12` — pins both the indexing and the weight normalization.
- **Deep-OTM call** (S=100, K=10000): result < `1e-6`.
- **Deep-ITM call** (S=10000, K=100): `S - K - 1 < result < S` (above intrinsic, below no-arb upper bound).
- **T-axis sanity**: price for `f=1/8760` < price for `f=1/365`; both > 0.

### B) Independent reference impl (`TestEverlastingMatchesReference`)

New file: `core/everlasting_reference.py`. Direct, unoptimized transcription of the Paradigm formula using **mutating accumulators** (not exponentiation):

```python
def reference_everlasting_price(S, K, sigma, r, f, option_type, N=200):
    total = 0.0
    weight = 0.5
    T = f
    for _ in range(N):
        total += weight * bs_price(S, K, T, sigma, r, option_type)
        weight *= 0.5
        T += f
    return total
```

Same shape for `reference_everlasting_greeks`. Re-implements aggregation from scratch — does not import from `core/everlasting.py`.

Parametrized agreement test grid:
- `S ∈ {10, 100, 1000, 100_000}`
- `K/S ∈ {0.5, 0.8, 1.0, 1.2, 2.0}`
- `σ ∈ {0.1, 0.5, 1.0, 2.0}`
- `f ∈ {1/8760, 1/365, 1/52}`
- `option_type ∈ {CALL, PUT}`

4 × 5 × 4 × 3 × 2 = 480 cases. Production must match reference within `1e-10` relative for price and `1e-10` absolute for each Greek.

### Property tests (`TestEverlastingProperties`)

- **Put-call parity**: `C - P ≈ S - K · Σ_{n=1}^N (1/2)^n · exp(-r·n·f)`. Closed form on the right.
- **Monotonicity**: price strictly increases in σ; ATM call delta ∈ (0.4, 0.6); call price increases in S.
- **`equivalent_dte` consistency**: numerically compute `Σ n·(1/2)^n · f` via the production iterator and assert equals `2f` within `1e-9`.
- **Single-pass identity**: Greeks via `everlasting_price_and_greeks` exactly equal Greeks via separate calls.

### What we explicitly don't test here

- Numeric values from Paradigm/Everstrike papers (deferred).
- `bs_price` / `bs_greeks` correctness (we trust `tests/test_black_scholes.py` for this spec).

## Cascade triage protocol

After the production fix, run the full `pytest` suite once. Classify every failure:

**Bucket 1 — test baked in old wrong number.** Replace the expected number with one obtained from `reference_everlasting_price` (the independent reference impl), never from running the production impl. If the assertion was checking shape rather than a specific value, replace with a property check.

**Bucket 2 — test asserted a property that should still hold but doesn't.** Investigate; this is a signal of a non-trivial regression.

**Bucket 3 — test surfaced a real downstream bug previously masked.** Do **not** fix in this spec. Log to the Findings section, adjust the test minimally to match the (now-correct) output with an inline comment marking the finding as a follow-up bug.

**Discipline:** new expected numbers come *only* from the reference impl, never from the code under test.

**Stopping condition:** all tests green; any Bucket-3 findings documented in Findings.

**Excluded from cascade:** demo scripts and seed data (no assertions to update).

## Same-pattern audit

After tests are green, ~10 minute survey for the same anti-pattern (loop indexed from 0 where n is a time/period coordinate). Greps:

1. `for n in range(` in `core/` and `engine/` — manual inspect each.
2. `range(n_terms`, `range(n_periods`, `range(N)` patterns.
3. `0.5 ** n`, `** (n + 1)`, `* n` series-coefficient patterns.
4. Visual scan: `core/vol_surface.py`, `engine/funding_engine.py`, `core/strategies.py`.

For each candidate, classify:
- **Clean** (e.g., array indexing): ignore.
- **Same bug**: log to Findings as a new bug-queue entry. Do **not** fix in this spec.
- **Needs review** (math not verifiable by inspection): log, flag for future audit.

If more than ~5 candidates need real verification, abort the sweep and log "extensive surface, needs dedicated audit".

## Findings (filled during execution)

### Cascade triage (2026-05-01)

**Result: clean.** Full suite ran 1035 passed, 18 skipped, 0 failed after the production fix. No Bucket-1, Bucket-2, or Bucket-3 work. No tests required updating.

**Meta-finding (logged for future bug-queue):** This is a *negative* signal about the pre-fix test suite. A bug that doubled every everlasting price and Greek shipped through the suite without a single assertion failing — because every existing test was shape-based ("price > 0", "delta ∈ (0.45, 0.55)", "theta < 0", etc.) rather than value-based. The `tests/test_black_scholes.py` audit (deferred follow-up) inherits this risk; future test design for math modules should include reference-impl-derived value checks, not just property checks.

### Same-pattern audit (2026-05-01)

| File:line | Pattern | Verdict |
| --- | --- | --- |
| `core/everlasting.py:44` | `for n in range(1, n_terms + 1): yield 0.5**n, n*f` | **clean** (just-fixed code, indexes from 1) |
| `core/everlasting_reference.py:33,52` | `for _ in range(N): … weight *= 0.5; T += f` | **clean** (loop var is `_`; uses mutating accumulators starting at `weight=0.5, T=f`) |
| `core/vol_surface.py:94-96` | `decay = self._lambda ** dt` (EWMA update) | **clean** (exponent is wall-clock `dt`, not a loop index) |
| `core/vol_surface.py:205` | `for i in range(len(strikes) - 1):` | **clean** (`i` is a strike-array index, not a period coordinate) |
| `core/strategies.py:67` | `for i in range(n_points + 1): S_test = spot_lo + i*step` | **clean** (`i` is a spot-grid index; `+1` includes endpoint) |
| `core/strategies.py:84` | `for i in range(len(payoff_points) - 1):` | **clean** (array index for zero-crossing detection) |
| `engine/funding_engine.py` | (no matches) | **clean** |

**Summary:** 7 candidates, 7 clean, 0 needs-review, 0 same-bug. No new bug-queue entries from this audit.

## Deferred follow-ups

1. **Paradigm/Everstrike published reference numbers.** Compare production output against numeric values from the original whitepapers. Adds external grounding beyond our two internal cross-checks. Was approach C from question 2.
2. **`bs_price` / `bs_greeks` correctness audit.** This spec trusts `tests/test_black_scholes.py`, which has the same "test calibrated against the implementation" failure mode that produced bug #1. Needs its own brainstorm + reference-impl harness.

## Constraints honored

- Do not commit anything (per user instruction at start of session).
- One bug at a time — bugs #2–#5 and all "high" items are explicitly out of scope.
