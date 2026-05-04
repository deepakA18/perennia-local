"""Insurance-fund-linked dynamic risk limits + stale-external-vol tracking.

Two tightly-coupled features in one file because they share the risk-loop
integration point and most of the test scaffolding.

Pinning:
  - Hysteresis state machine: tighten thresholds 10% / 5%; release 12% / 7%.
  - Recovery steps through one band at a time (CRITICAL → WARNING →
    HEALTHY), but degradation can skip on a fast crash.
  - effective_* properties scale by 0.5 (warning) / 0.25 (critical).
  - Stale-external tracking diffs against last call's set; emits
    DEGRADED on new stales, RECOVERED on returns to fresh.
"""

from __future__ import annotations

import time

import pytest

from engine.risk_engine import (
    FundHealthState,
    HaltReason,
    RiskAlert,
    RiskConfig,
    RiskEngine,
)


@pytest.fixture
def engine() -> RiskEngine:
    return RiskEngine(config=RiskConfig())


@pytest.fixture
def fixed_time(monkeypatch: pytest.MonkeyPatch):
    """Same fixture pattern as test_halt_state.py for time control."""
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


def _ratio(engine: RiskEngine, ratio: float) -> FundHealthState:
    """Set the engine's fund-health from a target ratio. Total margin is
    fixed at 100 to make the fund balance just `ratio * 100`."""
    return engine.update_fund_health(
        insurance_fund=ratio * 100.0,
        total_margin_locked=100.0,
    )


class TestFundHealthInitialState:
    def test_fresh_engine_is_healthy(self, engine):
        assert engine.fund_health == FundHealthState.HEALTHY

    def test_no_exposure_is_healthy(self, engine):
        # Even with zero insurance, no exposure means no risk → healthy.
        result = engine.update_fund_health(
            insurance_fund=0.0, total_margin_locked=0.0,
        )
        assert result == FundHealthState.HEALTHY


class TestThresholdTransitionsFromHealthy:
    def test_healthy_stays_healthy_above_warning_threshold(self, engine):
        assert _ratio(engine, 0.20) == FundHealthState.HEALTHY
        assert _ratio(engine, 0.10) == FundHealthState.HEALTHY  # exactly at 10% = NOT below

    def test_drop_into_warning(self, engine):
        # Just below 10%.
        assert _ratio(engine, 0.099) == FundHealthState.WARNING

    def test_drop_into_critical_skips_warning_on_fast_crash(self, engine):
        # ratio < 5% directly → CRITICAL even though we were HEALTHY.
        assert _ratio(engine, 0.04) == FundHealthState.CRITICAL


class TestTransitionsFromWarning:
    def test_warning_to_critical_when_ratio_drops_below_5pct(self, engine):
        _ratio(engine, 0.08)  # in WARNING
        assert engine.fund_health == FundHealthState.WARNING
        assert _ratio(engine, 0.04) == FundHealthState.CRITICAL

    def test_warning_does_not_release_at_warning_tighten_threshold(self, engine):
        """Hysteresis: WARNING doesn't go HEALTHY at 10% — needs ≥ 12%."""
        _ratio(engine, 0.08)  # in WARNING
        assert _ratio(engine, 0.10) == FundHealthState.WARNING
        assert _ratio(engine, 0.119) == FundHealthState.WARNING

    def test_warning_releases_at_release_threshold(self, engine):
        _ratio(engine, 0.08)
        assert _ratio(engine, 0.12) == FundHealthState.HEALTHY


class TestTransitionsFromCritical:
    def test_critical_does_not_release_at_critical_tighten_threshold(self, engine):
        """Hysteresis: CRITICAL doesn't go WARNING at 5% — needs ≥ 7%."""
        _ratio(engine, 0.04)  # in CRITICAL
        assert _ratio(engine, 0.05) == FundHealthState.CRITICAL
        assert _ratio(engine, 0.069) == FundHealthState.CRITICAL

    def test_critical_releases_to_warning_at_release_threshold(self, engine):
        _ratio(engine, 0.04)
        assert _ratio(engine, 0.07) == FundHealthState.WARNING

    def test_critical_does_not_skip_to_healthy_on_fast_recovery(self, engine):
        """Even if ratio jumps from 4% to 50%, we step through WARNING.
        Conservative recovery: confirm health one tick at a time."""
        _ratio(engine, 0.04)
        assert _ratio(engine, 0.50) == FundHealthState.WARNING
        # Next tick at high ratio → HEALTHY.
        assert _ratio(engine, 0.50) == FundHealthState.HEALTHY


class TestHysteresisNoFlickerAtBoundary:
    """The whole point of separate tighten/release thresholds: hovering
    at the boundary should not cause oscillation each tick."""

    def test_hovering_at_warning_tighten_does_not_oscillate(self, engine):
        # Drop in.
        _ratio(engine, 0.099)
        # Hover between 0.10 and 0.119 — all should stay WARNING.
        for r in (0.105, 0.115, 0.10, 0.118):
            assert _ratio(engine, r) == FundHealthState.WARNING

    def test_hovering_at_critical_tighten_does_not_oscillate(self, engine):
        _ratio(engine, 0.04)
        # Hover between 0.05 and 0.069 — all should stay CRITICAL.
        for r in (0.055, 0.065, 0.05, 0.069):
            assert _ratio(engine, r) == FundHealthState.CRITICAL


class TestEffectiveLimits:
    def test_healthy_means_no_scaling(self, engine):
        cfg = engine.config
        assert engine.effective_max_total_oi == cfg.max_total_oi
        assert engine.effective_max_portfolio_delta == cfg.max_portfolio_delta
        assert engine.effective_max_size_per_position == cfg.max_size_per_position
        assert engine.effective_vol_spike_multiplier == cfg.vol_spike_multiplier

    def test_warning_scales_to_50pct(self, engine):
        _ratio(engine, 0.08)
        cfg = engine.config
        assert engine.effective_max_total_oi == cfg.max_total_oi * 0.5
        assert engine.effective_max_portfolio_delta == cfg.max_portfolio_delta * 0.5
        assert engine.effective_max_size_per_position == cfg.max_size_per_position * 0.5
        assert engine.effective_vol_spike_multiplier == cfg.vol_spike_multiplier * 0.5

    def test_critical_scales_to_25pct(self, engine):
        _ratio(engine, 0.04)
        cfg = engine.config
        assert engine.effective_max_total_oi == cfg.max_total_oi * 0.25
        assert engine.effective_max_portfolio_delta == cfg.max_portfolio_delta * 0.25
        assert engine.effective_max_size_per_position == cfg.max_size_per_position * 0.25
        assert engine.effective_vol_spike_multiplier == cfg.vol_spike_multiplier * 0.25

    def test_returning_to_healthy_lifts_scaling(self, engine):
        _ratio(engine, 0.04)  # CRITICAL
        _ratio(engine, 0.08)  # → WARNING (one step recovery)
        _ratio(engine, 0.20)  # → HEALTHY
        assert engine.effective_max_total_oi == engine.config.max_total_oi


class TestVolSpikeUsesEffectiveMultiplier:
    """Regression coverage for the call-site switch: check_vol_spike must
    use the scaled multiplier, not raw config."""

    def test_warning_state_makes_vol_spike_more_sensitive(
        self, engine, fixed_time,
    ):
        # In healthy mode, current_vol = 1.5 × ewma → no halt (multiplier 3.0).
        assert engine.check_vol_spike(current_5min_vol=0.90, ewma_vol=0.60) is False

        # Drop to WARNING (effective multiplier = 1.5).
        _ratio(engine, 0.08)
        # Same 1.5× ratio now exceeds the scaled multiplier → halt arms.
        # Use a fresh engine to avoid stale halt state from prior call.
        engine2 = RiskEngine(config=RiskConfig())
        engine2.update_fund_health(insurance_fund=8.0, total_margin_locked=100.0)
        assert engine2.check_vol_spike(current_5min_vol=0.95, ewma_vol=0.60) is True


class TestRiskEventsEmittedOnTransitions:
    def _alerts(self, engine):
        return [e.alert for e in engine._risk_events]

    def test_healthy_to_warning_emits_degraded(self, engine):
        _ratio(engine, 0.08)
        assert RiskAlert.FUND_HEALTH_DEGRADED in self._alerts(engine)

    def test_healthy_to_critical_emits_degraded(self, engine):
        _ratio(engine, 0.04)
        assert RiskAlert.FUND_HEALTH_DEGRADED in self._alerts(engine)

    def test_recovery_emits_recovered_only_on_return_to_healthy(self, engine):
        _ratio(engine, 0.04)  # CRITICAL — DEGRADED event
        engine._risk_events.clear()
        _ratio(engine, 0.08)  # → WARNING
        # WARNING is still a degraded state, not "recovered".
        # The transition CRITICAL → WARNING is a partial recovery; we
        # don't emit RECOVERED until full HEALTHY.
        assert RiskAlert.FUND_HEALTH_RECOVERED not in self._alerts(engine)

        engine._risk_events.clear()
        _ratio(engine, 0.20)  # → HEALTHY
        assert RiskAlert.FUND_HEALTH_RECOVERED in self._alerts(engine)

    def test_no_event_when_state_unchanged(self, engine):
        _ratio(engine, 0.20)  # HEALTHY → HEALTHY
        assert self._alerts(engine) == []


class TestStaleExternalVolTracking:
    """update_stale_external_state diffs against the last set, emits
    transition events, and exposes the current set via property."""

    def _alerts(self, engine):
        return [e.alert for e in engine._risk_events]

    def test_initial_state_is_empty(self, engine):
        assert engine.stale_external_vol_assets == []

    def test_first_stale_call_emits_event(self, engine):
        engine.update_stale_external_state(["BTC"])
        assert engine.stale_external_vol_assets == ["BTC"]
        assert RiskAlert.STALE_EXTERNAL_VOL in self._alerts(engine)

    def test_repeated_call_with_same_assets_no_new_event(self, engine):
        engine.update_stale_external_state(["BTC"])
        engine._risk_events.clear()
        engine.update_stale_external_state(["BTC"])
        # No new event — state unchanged.
        assert engine._risk_events == []

    def test_recovery_emits_recovered_event(self, engine):
        engine.update_stale_external_state(["BTC"])
        engine._risk_events.clear()
        engine.update_stale_external_state([])
        assert RiskAlert.STALE_EXTERNAL_VOL_RECOVERED in self._alerts(engine)
        assert engine.stale_external_vol_assets == []

    def test_partial_change_emits_only_for_diff(self, engine):
        engine.update_stale_external_state(["BTC", "ETH"])
        engine._risk_events.clear()
        engine.update_stale_external_state(["ETH", "SOL"])
        # BTC recovered, SOL newly stale, ETH unchanged.
        alerts = self._alerts(engine)
        assert RiskAlert.STALE_EXTERNAL_VOL_RECOVERED in alerts  # BTC
        assert RiskAlert.STALE_EXTERNAL_VOL in alerts  # SOL
        assert engine.stale_external_vol_assets == ["ETH", "SOL"]


class TestVolSurfaceStaleHelpers:
    """is_external_stale + external_age_seconds on VolSurface itself.
    These feed Components.get_stale_external_vol_assets which feeds the
    risk-engine update."""

    def test_never_loaded_external_is_not_stale(self):
        from core.vol_surface import VolSurface

        s = VolSurface()
        assert s.is_external_stale() is False
        assert s.external_age_seconds() is None

    def test_just_loaded_external_is_not_stale(self):
        from core.vol_surface import VolSurface

        s = VolSurface()
        s.update_external_iv(atm_iv=0.65)
        assert s.is_external_stale() is False
        assert s.external_age_seconds() is not None
        assert s.external_age_seconds() < 5.0  # just loaded

    def test_old_external_is_stale(self):
        from core.vol_surface import VolSurface

        s = VolSurface()
        s.update_external_iv(atm_iv=0.65)
        # Advance "now" past the staleness threshold (default 120s).
        future = time.time() + 200.0
        assert s.is_external_stale(now=future) is True


class TestRiskSummarySurfacesEverything:
    """get_risk_summary should expose enough for an operator dashboard
    to see fund health and stale external vol without log scraping."""

    @pytest.mark.asyncio
    async def test_summary_includes_fund_and_stale_fields(
        self, engine, monkeypatch,
    ):
        # Stub the state-module DB calls.
        async def stub_zero():
            return 0
        async def stub_empty():
            return []
        async def stub_balance():
            return 50.0
        async def stub_margin():
            return 0.0
        async def stub_order_margin(user=None):
            return 0.0
        async def stub_positions(user=None):
            return []

        from engine import state as eng_state
        monkeypatch.setattr(eng_state, "get_open_positions", stub_positions)
        monkeypatch.setattr(eng_state, "total_margin_locked", lambda user=None: stub_margin())
        monkeypatch.setattr(
            eng_state, "total_order_margin_reserved", stub_order_margin,
        )
        monkeypatch.setattr(eng_state, "get_insurance_fund_balance", stub_balance)

        engine.update_stale_external_state(["BTC"])
        summary = await engine.get_risk_summary()
        assert summary["fund_health"] == "healthy"  # no exposure → healthy
        assert summary["risk_limit_scale"] == 1.0
        assert summary["stale_external_vol_assets"] == ["BTC"]
        assert "effective_max_total_oi" in summary
