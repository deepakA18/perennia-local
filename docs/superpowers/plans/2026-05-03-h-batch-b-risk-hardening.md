# H-Batch B Risk-Engine Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two risk-engine hardening fixes — pre-emptive OI/delta capacity check (H6) blocks new opens that breach limits; strike-aware spread sampling (H7) widens `compute_spread_margin`'s eval grid to capture max loss at every leg's strike.

**Architecture:** Add `check_capacity_for_new_position` method to `RiskEngine`; wire into `open_position`. Replace narrow ±30% spot grid in `compute_spread_margin` with strike-aware union grid (all leg strikes + ±5% perturbations + ±50% spot range).

**Tech Stack:** Python 3.11, pytest. Test command: `make test`.

**Spec:** [docs/superpowers/specs/2026-05-03-h-batch-b-risk-hardening-design.md](../specs/2026-05-03-h-batch-b-risk-hardening-design.md)

**No-commit constraint:** Per user instruction, this plan does **not** create git commits.

---

## File Structure

| File | Action |
| --- | --- |
| `engine/risk_engine.py` | **Modify** — add `check_capacity_for_new_position` method. |
| `engine/options_book.py` | **Modify** — call new check in `open_position`. |
| `core/margin.py` | **Modify** — replace `spot_range` in `compute_spread_margin`. |
| `tests/test_h_batch_b.py` | **Create** — H6 capacity tests (mock state.*), H7 sampling tests. |

---

## Task 1: H6 — `check_capacity_for_new_position` on RiskEngine

**Files:**
- Modify: `engine/risk_engine.py`
- Create: `tests/test_h_batch_b.py`

- [ ] **Step 1: Write failing tests**

Create `tests/test_h_batch_b.py`:

```python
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
        """A new position that REDUCES net delta should always be allowed
        (caller intent: deleveraging). But with current limits, even reducing
        from -50 to -45 is still over the limit. Test: when the result is
        still in breach, we still reject (don't be clever about direction)."""
        async def fake_get_open_positions(**kwargs):
            return []
        async def fake_net_delta(asset):
            return 100.0
        monkeypatch.setattr("engine.state.get_open_positions", fake_get_open_positions)
        monkeypatch.setattr("engine.state.net_delta", fake_net_delta)

        # 100 + (-5) = 95, still > 10. Reject.
        # (Note: this is consistent — capacity check sees post-trade state,
        # doesn't reason about direction. A more forgiving check is a follow-up.)
        ok, reason = await risk_engine.check_capacity_for_new_position(
            asset="BTC", size=1.0, expected_delta=-5.0,
        )
        assert ok is False
        assert reason == "delta_breach"
```

- [ ] **Step 2: Run, expect AttributeError on missing method**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_b.py -v 2>&1 | tail -15`
Expected: failures with `AttributeError: 'RiskEngine' object has no attribute 'check_capacity_for_new_position'`.

- [ ] **Step 3: Add the method to `RiskEngine`**

Edit `engine/risk_engine.py`. Add this method just below `validate_new_position` (around line 420):

```python
    async def check_capacity_for_new_position(
        self, *, asset: str, size: float, expected_delta: float,
    ) -> tuple[bool, str]:
        """Reject if the new position would push protocol-wide OI or net delta
        past the configured limits. Pre-emptive (was: events-only after-the-fact).

        Returns (True, "ok") or (False, reason) where reason is "oi_breach" or
        "delta_breach". Caller maps these to a user-visible TradeError.
        """
        all_positions = await state.get_open_positions()
        new_total_oi = sum(p.size for p in all_positions) + abs(size)
        if new_total_oi > self.config.max_total_oi:
            return False, "oi_breach"

        current_net_delta = await state.net_delta(asset)
        new_net_delta = current_net_delta + expected_delta
        if abs(new_net_delta) > self.config.max_portfolio_delta:
            return False, "delta_breach"

        return True, "ok"
```

- [ ] **Step 4: Run, expect green**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_b.py -v 2>&1 | tail -15`
Expected: 7 PASS in `TestCapacityCheckOI` + `TestCapacityCheckDelta`.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -3`
Expected: 1286 baseline + 7 = ~1293 passed.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat engine/risk_engine.py
```
**Do not commit.**

---

## Task 2: H6 — Wire capacity check into `open_position`

**Files:**
- Modify: `engine/options_book.py:84-206` (the `open_position` method).

- [ ] **Step 1: Add the capacity check after `validate_new_position`**

Read the open_position function around the `validate_new_position` call site (around lines 119-133). Find:

```python
        ok, reason = await self.risk_engine.validate_new_position(
            user=user,
            size=size,
            margin_required=margin_required,
            reserved_margin_credit=reserved_margin_credit,
        )
        if not ok:
            if reason == "trading_halted":
                reasons = ", ".join(r.value for r in self.risk_engine.halt_reasons) or "unknown"
                raise TradeError(f"Trading halted: {reasons}", reason, 409)
            if reason == "close_only_freeze":
                raise TradeError("Account is in close-only freeze", reason, 409)
            if reason == "maintenance_breach":
                raise TradeError("Account is under maintenance/liquidation restrictions", reason, 409)
            raise TradeError(reason, "validation_failed", 400)
```

Add this block immediately after the existing `if not ok:` block (and before the `# Create position atomically` comment):

```python
        # H6: Pre-emptive protocol-wide capacity check (OI / net delta).
        # Was previously events-only in check_all() — now blocks new opens.
        sign = 1.0 if is_long else -1.0
        expected_delta = greeks.delta * size * sign
        cap_ok, cap_reason = await self.risk_engine.check_capacity_for_new_position(
            asset=asset, size=size, expected_delta=expected_delta,
        )
        if not cap_ok:
            raise TradeError(f"Capacity breach: {cap_reason}", cap_reason, 409)
```

- [ ] **Step 2: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: same green count as before this task. The new code is only triggered when capacity limits would be exceeded; existing tests don't push to that boundary.

- [ ] **Step 3: Checkpoint**

```bash
git diff --stat engine/options_book.py
```
**Do not commit.**

---

## Task 3: H7 — Strike-aware spread sampling

**Files:**
- Modify: `core/margin.py::compute_spread_margin` (around line 122).
- Modify: `tests/test_h_batch_b.py` (append).

- [ ] **Step 1: Append failing tests**

Append to `tests/test_h_batch_b.py`:

```python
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
        # Spot=150, strikes at 100 and 200 (outside ±30%=[105, 195]).
        legs = [
            Leg(strike=100.0, option_type=OptionType.CALL, side=Side.LONG, size=1.0),
            Leg(strike=200.0, option_type=OptionType.CALL, side=Side.SHORT, size=1.0),
        ]
        result = compute_spread_margin(S=150.0, sigma=0.5, legs=legs)
        # Margin should be at least the long premium (floor for defined-risk
        # strategies in compute_spread_margin).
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
```

- [ ] **Step 2: Run, expect failures**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_b.py::TestSpreadMarginStrikeAwareSampling -v 2>&1 | tail -15`
Expected: failures (current code doesn't sample at K=100, K=200 for spot=150 since they're outside ±30%; doesn't include strike perturbations).

- [ ] **Step 3: Update `compute_spread_margin`'s spot grid**

Edit `core/margin.py`. Find the line in `compute_spread_margin` (around line 122):

```python
    # evaluate portfolio P&L across spot range
    spot_range = [S * (1.0 + x * 0.01) for x in range(-30, 31)]
```

Replace with:

```python
    # H7 fix: strike-aware sampling grid. Always sample at every leg's strike
    # (kink point), ±5% around each strike (local gamma curvature), and a
    # wide ±50% grid around current spot (matches bug #5's SPAN range).
    strike_points: set[float] = set()
    for leg in legs:
        strike_points.add(leg.strike)
        strike_points.add(leg.strike * 0.95)
        strike_points.add(leg.strike * 1.05)
    for x in range(-50, 51):
        strike_points.add(S * (1.0 + x * 0.01))
    spot_range = sorted(p for p in strike_points if p > 0)
```

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_h_batch_b.py::TestSpreadMarginStrikeAwareSampling -v 2>&1 | tail -10`
Expected: 4 PASS.

- [ ] **Step 5: Run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`
Expected: green.

- [ ] **Step 6: Checkpoint**

```bash
git diff --stat core/margin.py
```
**Do not commit.**

---

## Task 4: Cascade triage

- [ ] **Step 1: Run full suite, classify any failures**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -5`

Per protocol — Bucket 1/2/3 classification.

- [ ] **Step 2: If clean, append to spec Findings**

```markdown
### Cascade triage (2026-05-03)

**Result: clean.** Suite ran <N> passed, 18 skipped, 0 failed. Continues the bug #1–#5 + H-batch-A pattern.
```

- [ ] **Step 3: Checkpoint**

```bash
git status --short
```
**Do not commit.**

---

## Task 5: Final verification

- [ ] **Step 1: Re-run full suite**

Run: `PYTHONPATH=. uv run --python 3.11 python -m pytest tests/ 2>&1 | tail -3`

- [ ] **Step 2: Print final summary**

Output to user:
- Tests added (~11).
- Cascade-triage edits, by bucket.
- Final test-suite count.
- Mainnet completion path (per-asset OI limits, dynamic delta scaling, runtime breach response).
- Reminder: nothing committed.

---

## Self-Review

**Spec coverage:** H6 → Tasks 1+2; H7 → Task 3; cascade → Task 4; final → Task 5.

**Placeholder scan:** No "TBD" / "TODO" / "fill in details".

**Type consistency:** `check_capacity_for_new_position(*, asset: str, size: float, expected_delta: float) -> tuple[bool, str]` consistent across spec, Task 1 implementation, Task 1 tests, and Task 2 caller. `_FakePosition` has the minimum fields required by the implementation (asset, size).

**No-commit constraint:** All "Step N: Commit" replaced with "Step N: Checkpoint".
