"""Unit tests for RiskEngine halt state machine.

The halt state machine has two independent halt deadlines (vol-spike, stale-data)
and a derived is_halted boolean. These tests pin the transitions, composition,
and cooldown semantics.
"""

import time

import pytest

from engine.risk_engine import HaltReason, RiskConfig, RiskEngine


@pytest.fixture
def risk_engine() -> RiskEngine:
    return RiskEngine(config=RiskConfig())


@pytest.fixture
def fixed_time(monkeypatch: pytest.MonkeyPatch):
    """Lets a test set time.time() to a controlled value."""
    state = {"now": 1_000_000.0}

    def fake_time() -> float:
        return state["now"]

    monkeypatch.setattr(time, "time", fake_time)

    class Clock:
        def set(self, t: float) -> None:
            state["now"] = t

        def advance(self, dt: float) -> None:
            state["now"] += dt

    return Clock()


class TestHaltStateMachineFreshInit:
    def test_fresh_engine_is_not_halted(self, risk_engine):
        assert risk_engine.is_halted is False

    def test_fresh_engine_has_no_halt_reasons(self, risk_engine):
        assert risk_engine.halt_reasons == []


class TestStaleDataHalt:
    def test_arm_stale_data_halt_makes_engine_halted(self, risk_engine, fixed_time):
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        assert risk_engine.is_halted is True
        assert HaltReason.STALE_DATA in risk_engine.halt_reasons

    def test_stale_data_halt_clears_after_cooldown_without_re_arm(
        self, risk_engine, fixed_time,
    ):
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        assert risk_engine.is_halted is True

        fixed_time.advance(11.0)  # past cooldown deadline
        assert risk_engine.is_halted is False
        assert HaltReason.STALE_DATA not in risk_engine.halt_reasons

    def test_repeated_arm_extends_until(self, risk_engine, fixed_time):
        """Each watcher tick observing stale data should refresh the deadline."""
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        fixed_time.advance(8.0)  # halt still active (deadline at +10)
        assert risk_engine.is_halted is True

        risk_engine.arm_stale_data_halt(cooldown=10.0)  # re-arm at now+10
        fixed_time.advance(8.0)  # 8s after re-arm; deadline now at +18 from original
        assert risk_engine.is_halted is True

        fixed_time.advance(3.0)  # 11s after the second arm
        assert risk_engine.is_halted is False


class TestVolSpikeHaltStillWorks:
    """Regression coverage — the existing vol-spike halt mechanism must not
    be broken by adding the stale-data halt."""

    def test_vol_spike_arms_halt(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        assert risk_engine.is_halted is True
        assert HaltReason.VOL_SPIKE in risk_engine.halt_reasons

    def test_vol_spike_clears_after_until(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        fixed_time.advance(11.0)
        assert risk_engine.is_halted is False


class TestHaltComposition:
    def test_either_reason_active_means_halted(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        # No stale-data arm; only vol-spike active.
        assert risk_engine.is_halted is True

        fresh_engine = RiskEngine(config=RiskConfig())
        fresh_engine.arm_stale_data_halt(cooldown=10.0)
        # No vol-spike arm; only stale-data active.
        assert fresh_engine.is_halted is True

    def test_both_reasons_listed_when_both_active(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 10.0
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        reasons = risk_engine.halt_reasons
        assert HaltReason.VOL_SPIKE in reasons
        assert HaltReason.STALE_DATA in reasons

    def test_one_reason_lifts_other_persists(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 5.0
        risk_engine.arm_stale_data_halt(cooldown=20.0)

        fixed_time.advance(10.0)  # vol-spike expired (deadline at +5), stale still alive (at +20)
        assert risk_engine.is_halted is True
        assert HaltReason.VOL_SPIKE not in risk_engine.halt_reasons
        assert HaltReason.STALE_DATA in risk_engine.halt_reasons

    def test_both_reasons_clear(self, risk_engine, fixed_time):
        risk_engine._vol_halt_until = time.time() + 5.0
        risk_engine.arm_stale_data_halt(cooldown=10.0)
        fixed_time.advance(11.0)
        assert risk_engine.is_halted is False
        assert risk_engine.halt_reasons == []


class TestHedgeFailureHalt:
    """Hedge-failure circuit breaker. After N consecutive hedge order
    failures on any symbol, RiskEngine arms a halt for cooldown seconds.
    """

    def _config(self, threshold: int = 3, cooldown: float = 60.0) -> RiskConfig:
        return RiskConfig(
            hedge_failure_threshold=threshold,
            hedge_failure_cooldown=cooldown,
        )

    def test_fresh_engine_has_no_hedge_failure_halt(self, fixed_time):
        engine = RiskEngine(config=self._config())
        assert engine.is_halted is False
        assert HaltReason.HEDGE_FAILURE not in engine.halt_reasons

    def test_success_only_never_arms(self, fixed_time):
        engine = RiskEngine(config=self._config())
        for _ in range(10):
            engine.report_hedge_outcome("BTC", success=True)
        assert engine.is_halted is False

    def test_failures_below_threshold_do_not_arm(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=3))
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=False)
        # 2 < 3 → no halt yet
        assert engine.is_halted is False

    def test_threshold_failures_arm_halt(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=3, cooldown=60.0))
        for _ in range(3):
            engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is True
        assert HaltReason.HEDGE_FAILURE in engine.halt_reasons

    def test_halt_expires_after_cooldown(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=3, cooldown=60.0))
        for _ in range(3):
            engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is True

        fixed_time.advance(61.0)
        assert engine.is_halted is False
        assert HaltReason.HEDGE_FAILURE not in engine.halt_reasons

    def test_success_resets_counter(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=3, cooldown=60.0))
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=True)  # reset
        # Two more failures should NOT trip the halt — counter restarted.
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is False

    def test_counters_are_per_symbol(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=3, cooldown=60.0))
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("ETH", success=False)
        # BTC at 2 failures, ETH at 1 — neither alone crosses threshold.
        assert engine.is_halted is False

        # Push BTC over the line — halt arms even though ETH is below threshold.
        engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is True
        assert HaltReason.HEDGE_FAILURE in engine.halt_reasons

    def test_post_cooldown_failure_rearms_without_intervening_success(
        self, fixed_time,
    ):
        """Counter is NOT reset by halt expiry — a single more failure after
        cooldown re-arms the halt. Confirms that recovery requires a real
        successful fill, not just time."""
        engine = RiskEngine(config=self._config(threshold=3, cooldown=60.0))
        for _ in range(3):
            engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is True

        fixed_time.advance(61.0)
        assert engine.is_halted is False

        # One more failure — counter at 4 ≥ threshold → halt re-arms immediately.
        engine.report_hedge_outcome("BTC", success=False)
        assert engine.is_halted is True

    def test_emits_risk_event_on_arm(self, fixed_time):
        from engine.risk_engine import RiskAlert

        engine = RiskEngine(config=self._config(threshold=2, cooldown=60.0))
        engine.report_hedge_outcome("BTC", success=False)
        assert engine._risk_events == []
        engine.report_hedge_outcome("BTC", success=False)
        assert any(
            e.alert == RiskAlert.HEDGE_FAILURE for e in engine._risk_events
        )

    def test_composes_with_other_halts(self, fixed_time):
        engine = RiskEngine(config=self._config(threshold=2, cooldown=60.0))
        engine._vol_halt_until = time.time() + 5.0
        engine.arm_stale_data_halt(cooldown=10.0)
        engine.report_hedge_outcome("BTC", success=False)
        engine.report_hedge_outcome("BTC", success=False)

        reasons = engine.halt_reasons
        assert HaltReason.VOL_SPIKE in reasons
        assert HaltReason.STALE_DATA in reasons
        assert HaltReason.HEDGE_FAILURE in reasons


class TestHedgeEngineReportsOutcomes:
    """End-to-end: HedgeEngine.report wires through to RiskEngine when the
    risk_engine arg is supplied; no-op when it isn't."""

    def test_no_risk_engine_means_silent_noop(self, fixed_time):
        from engine.hedge_engine import HedgeEngine

        # Construct with risk_engine=None — _report should silently do nothing.
        # We avoid touching client/state by calling _report directly.
        h = HedgeEngine.__new__(HedgeEngine)
        h._risk_engine = None
        h._report("BTC", success=False)  # must not raise

    def test_with_risk_engine_propagates(self, fixed_time):
        from engine.hedge_engine import HedgeEngine

        risk = RiskEngine(config=RiskConfig(
            hedge_failure_threshold=2, hedge_failure_cooldown=60.0,
        ))
        h = HedgeEngine.__new__(HedgeEngine)
        h._risk_engine = risk

        h._report("BTC", success=False)
        h._report("BTC", success=False)
        assert risk.is_halted is True
        assert HaltReason.HEDGE_FAILURE in risk.halt_reasons


from api.main import _detect_stale_assets


class TestDetectStaleAssets:
    def test_empty_dict_returns_empty(self):
        assert _detect_stale_assets({}, now=1000.0, threshold=60.0) == []

    def test_all_fresh(self):
        # All assets updated 10s ago; threshold is 60s.
        result = _detect_stale_assets(
            {"BTC": 990.0, "ETH": 990.0}, now=1000.0, threshold=60.0,
        )
        assert result == []

    def test_one_stale(self):
        # BTC fresh, ETH stale.
        result = _detect_stale_assets(
            {"BTC": 990.0, "ETH": 100.0}, now=1000.0, threshold=60.0,
        )
        assert result == ["ETH"]

    def test_at_threshold_boundary_not_stale(self):
        # Exactly at threshold: NOT stale (strict greater-than).
        result = _detect_stale_assets(
            {"BTC": 940.0}, now=1000.0, threshold=60.0,
        )
        assert result == []

    def test_just_past_threshold_is_stale(self):
        result = _detect_stale_assets(
            {"BTC": 939.999}, now=1000.0, threshold=60.0,
        )
        assert result == ["BTC"]

    def test_returns_all_stale(self):
        result = _detect_stale_assets(
            {"BTC": 100.0, "ETH": 100.0, "SOL": 100.0}, now=1000.0, threshold=60.0,
        )
        assert sorted(result) == ["BTC", "ETH", "SOL"]


class TestStalePriceWatcherSmokeTest:
    """Drive the watcher's iteration logic manually — no asyncio.sleep —
    and verify the halt sets and clears across the lifecycle.

    The watcher's body is essentially:
        stale = _detect_stale_assets(...)
        if stale: risk.arm_stale_data_halt(...)
    so we can simulate ticks by calling those two functions directly.
    """

    def test_lifecycle_fresh_to_stale_to_fresh(self, fixed_time):
        risk = RiskEngine(config=RiskConfig())
        last_updates: dict[str, float] = {"BTC": 1_000_000.0}
        threshold = 60.0
        cooldown = 5.0

        # Tick 1: just observed, fresh.
        fixed_time.set(1_000_000.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

        # Tick 2: 30s elapsed, still fresh.
        fixed_time.set(1_000_030.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

        # Tick 3: 100s elapsed (past threshold), now stale → halt arms.
        fixed_time.set(1_000_100.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True
        assert HaltReason.STALE_DATA in risk.halt_reasons

        # Tick 4: 5s later, still stale (105s old), halt re-arms.
        fixed_time.set(1_000_105.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True

        # Feed recovers: timestamp updated to current time.
        last_updates["BTC"] = 1_000_106.0
        fixed_time.set(1_000_106.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        # No re-arm, but the deadline (1_000_105+5 = 1_000_110) hasn't expired yet.
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is True  # cooldown debounce

        # Tick 5: cooldown elapsed (1_000_110+ε without re-arm), halt clears.
        fixed_time.set(1_000_111.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        if stale:
            risk.arm_stale_data_halt(cooldown=cooldown)
        assert risk.is_halted is False

    def test_empty_updates_dict_does_not_halt(self, fixed_time):
        """At startup before any feed message, last_exchange_update is empty
        and we must not halt — wait until at least one feed observation arrives.
        """
        risk = RiskEngine(config=RiskConfig())
        last_updates: dict[str, float] = {}
        threshold = 60.0

        fixed_time.set(1_000_000.0)
        stale = _detect_stale_assets(last_updates, time.time(), threshold)
        assert stale == []
        # No arm called → halt remains inactive.
        assert risk.is_halted is False
