# H-Batch C: State Integrity / Atomicity — Design

**Date:** 2026-05-03
**Status:** Approved (awaiting plan)
**Bug refs:** H5, H8, H9, H10 from 2026-04-30 internal audit

## Problem

**H5 (`engine/state.py:443-453`):** `update_account_state` reads, mutates, commits — no version check. Two concurrent writers stomp each other. Risk-state transitions (`CLOSE_ONLY`, `PARTIAL_LIQUIDATION`, etc.) can race with order placement; the gate intended to block trading during liquidation can be bypassed.

**H8 (`engine/order_engine.py:235-248`):** Market orders skip the `effective["hedge_estimate"]["available"]` check that limit/IOC/FOK paths use. If Pacifica perp feed is down, market option orders fill regardless; unhedged delta accrues silently.

**H9 (`engine/funding_engine.py:142-159`):** Funding accrual (position update) and event log write are separate transactions. Crash between → position credited, no audit event, and on restart the in-memory `_last_settlement_ts=0` triggers immediate re-settlement → double-charge.

**H10 (`engine/funding_engine.py:206-217`):** `_last_settlement_ts + 3600.0` is exact wall-clock predictable. An MEV/HFT actor can place a large order right before settlement to influence the mark TWAP input, then unwind right after.

## Out of scope

- Persistent `_last_settlement_ts` (currently in-memory; full DB-backed durable settlement state is a larger spec).
- Per-user funding settlement times (all settle at one global moment).
- Adversarial-jitter / commit-reveal scheme for fully unpredictable settlement (cryptographic commitment is overkill for a hackathon prototype).
- All other audit items not in this batch.

## Solution

### H5 — `update_account_state_with_version`

Mirror the existing `update_position_with_version` pattern.

```python
# engine/state.py

async def update_account_state_with_version(
    user: str, expected_version: int, data: dict[str, Any],
) -> None:
    """Version-checked account update. Raises StaleStateError on mismatch.

    Caller must wrap in with_optimistic_retry if a retry-on-stale loop is
    desired. Otherwise the StaleStateError propagates.
    """
    async with await _get_session() as session:
        result = await session.execute(
            update(AccountState)
            .where(AccountState.user == user, AccountState.version == expected_version)
            .values(**data, version=AccountState.version + 1)
        )
        await session.commit()
        if result.rowcount == 0:
            raise StaleStateError("AccountState", user)
```

In `engine/risk_engine.py`, replace the three direct `state.update_account_state(...)` callers:

- **`refresh_account_state`** — wrap the existing read+compute+write block in `with_optimistic_retry` so a stale version triggers a re-read and recompute. The existing logic at line ~171 stays; only the `update_account_state(user, {...})` call switches to `update_account_state_with_version(user, account.version, {...})`.

- **`set_liquidation_in_progress`** and **`mark_account_liquidated`** — same treatment.

### H8 — Hedge availability check on market orders

The market branch (around line 235-248):

```python
# Old:
if input.order_type == "market":
    if self.risk_engine.is_halted:
        ...
    try:
        return await self._settle_fill(order.id, order, {
            "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
            "execution_price": live["quote"].ask if input.is_long else live["quote"].bid,
            "fill_size": input.size,
        })
    ...

# New:
if input.order_type == "market":
    if self.risk_engine.is_halted:
        ...
    effective = await self._get_effective_price(
        input.asset, input.is_long, input.size, live["quote"],
    )
    if not effective["hedge_estimate"]["available"]:
        return await self._reject_order(order.id, "Hedge unavailable")
    try:
        return await self._settle_fill(order.id, order, {
            "spot": live["spot"], "vol": live["vol"], "quote": live["quote"],
            "execution_price": effective["execution_price"](),
            "fill_size": input.size,
            "hedge_cost_total": effective["hedge_estimate"]["totalCost"],
        })
    ...
```

The fill price now reflects hedge slippage cost (matching limit/IOC/FOK behavior). New rejection reason `"Hedge unavailable"` is consistent with the existing pattern.

### H9 — Atomic accrual + event + idempotency window

Two-part fix.

**Part 1: atomic transaction.** Add `state.settle_funding_atomic(...)`:

```python
# engine/state.py

async def settle_funding_atomic(
    *,
    position_id: str,
    expected_version: int,
    position_update: dict[str, Any],
    event_data: dict[str, Any],
) -> str:
    """Atomically: version-checked position update + funding event insert.

    Both happen in a single SQL transaction. If either fails, both roll back.
    Returns the new event's id.
    """
    async with await _get_session() as session:
        async with session.begin():
            # Position version-checked update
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

            event = FundingEvent(**event_data)
            session.add(event)
        await session.refresh(event)
        return event.id
```

**Part 2: idempotency window.** In `_settle_position` (engine/funding_engine.py), check `pos.last_funding_ts` before doing any work. If it falls within the current settlement period (default: 30 minutes ago, half the funding period), skip:

```python
IDEMPOTENCY_WINDOW_SECONDS = 1800.0  # half of funding period (3600s)

async def _settle_position(self, pos, spot_prices, now):
    # H9 idempotency: skip if this position was settled within the window.
    if pos.last_funding_ts is not None:
        last_ts = pos.last_funding_ts.timestamp() if hasattr(pos.last_funding_ts, 'timestamp') else pos.last_funding_ts
        if now - last_ts < IDEMPOTENCY_WINDOW_SECONDS:
            return None
    ...
```

This protects against in-process retries and post-restart re-runs where `_last_settlement_ts=0` would otherwise trigger immediate re-settlement of every position.

### H10 — Settlement jitter

```python
# engine/funding_engine.py

import os
import random


def _settlement_jitter_max() -> float:
    """Read FUNDING_SETTLEMENT_JITTER_SEC env var. Default 60s."""
    try:
        return max(0.0, float(os.environ.get("FUNDING_SETTLEMENT_JITTER_SEC", "60")))
    except ValueError:
        return 60.0


class FundingEngine:
    def __init__(self, ...):
        ...
        self._last_settlement_ts: float = 0.0
        self._next_settlement_jitter: float = 0.0  # set when _last_settlement_ts is set

    @property
    def seconds_until_next_settlement(self) -> float:
        if self._last_settlement_ts == 0:
            return 0.0
        elapsed = time.time() - self._last_settlement_ts
        target = 3600.0 + self._next_settlement_jitter
        return max(0.0, target - elapsed)

    @property
    def next_settlement_ts(self) -> float:
        if self._last_settlement_ts == 0:
            return time.time()
        return self._last_settlement_ts + 3600.0 + self._next_settlement_jitter
```

In `settle_all`, when setting `_last_settlement_ts`, also set the next jitter:

```python
if not open_positions or events:
    self._last_settlement_ts = now
    self._next_settlement_jitter = random.uniform(
        -_settlement_jitter_max(), _settlement_jitter_max(),
    )
```

The jitter is set ONCE per period (when the previous settlement completes) and stays constant until the next settlement runs. Multiple `seconds_until_next_settlement` reads in the same period return monotonically-decreasing values converging to 0 — no unpredictability inside a period, only across periods.

## File changes

| File | Action |
| --- | --- |
| `engine/state.py` | Add `update_account_state_with_version`, `settle_funding_atomic`. |
| `engine/risk_engine.py` | Replace 3 `update_account_state` callers with version-checked variant + retry. |
| `engine/order_engine.py` | Compute `effective` for market orders; reject on hedge unavailable. |
| `engine/funding_engine.py` | Use `settle_funding_atomic`; add idempotency window; add jitter. |
| `tests/test_h_batch_c.py` | NEW — H5/H8/H9/H10 tests. |

## Tests (`tests/test_h_batch_c.py`)

**H5 (state-helper level, mocked DB):**
- Re-mock `state.update_account_state_with_version` and verify risk_engine callers pass `account.version` correctly.

**H8 (mocked hedge engine):**
- Market order with hedge available → fills (verify `_settle_fill` called).
- Market order with hedge unavailable → rejects with "Hedge unavailable".

**H9 (FundingEngine in isolation):**
- `_settle_position` returns `None` when `last_funding_ts` is within the idempotency window.
- `_settle_position` proceeds when `last_funding_ts` is outside window or None.

**H10 (FundingEngine in isolation):**
- `seconds_until_next_settlement` falls within `[3600 - jitter_max, 3600 + jitter_max]` after a settlement.
- Multiple reads in the same period return the same nominal target (deterministic within period).
- Jitter changes after a new settlement (different across periods).
- Env var override changes the jitter range.

## Cascade

H5 changes risk_engine internals; H8 changes order_engine market path; H9/H10 change funding_engine internals. Existing tests don't pin specific values for any of these, expected to be clean.

## Findings

### Cascade triage (2026-05-03)

**Result: clean.** Suite ran 1308 passed (= 1297 from H-batch-B + 11 new H-batch-C tests), 18 skipped, 0 failed at every checkpoint during Tasks 1–4. No Bucket-1, Bucket-2, or Bucket-3 work.

Continues the bug #1–#5 + H-batch-A + H-batch-B pattern. Every fix in this batch — adding jitter, idempotency, version checks, hedge gate — passed cascade silently. The pre-existing test suite is consistent in its permissiveness.

Minor test-mock notes (not cascade issues): the H8 test required the OrderEngine to be initialized with its full dependency surface (`get_fresh_spot`, `get_vol`, `quote_ttl_sec`), and the mock quote needed `margin_required`. Both were fixed inline.

## Deferred follow-ups

- **Persistent `_last_settlement_ts`** — currently in-memory; on restart, settlement state is lost. Persisting to DB would let the recovery be precise rather than relying on the idempotency window.
- **Per-user / per-position settlement timing** — settle at slightly different times across positions to smooth the impact, removing the global "single moment" target altogether.
- **Cryptographic commit-reveal** for fully unpredictable settlement timing.
- Per-asset OI/delta limits (deferred from H-batch-B).

## Constraints honored

- Do not commit anything.
- One batch (4 H-items) in one cycle.
- No DB schema changes.
