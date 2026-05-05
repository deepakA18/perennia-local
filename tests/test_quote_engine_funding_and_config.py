"""Audit-fix tests for quote_engine.py items 3 + 4:

  Item 3 — Funding-rate term in spread. Large |funding_rate| relative
            to fair value indicates carry stress / mispricing; the
            spread now widens defensively. Previously k_funding had no
            equivalent — funding rate was display-only.

  Item 4 — Per-asset spread config via QuoteEngineConfig + registry.
            Mirrors VolSurfaceConfig pattern: BTC tight, ETH/SOL/HYPE
            can be calibrated independently. Constructor params remain
            as fallback for assets not in the registry.
"""

from __future__ import annotations

import inspect

import pytest

from core.types import OptionType
from core.vol_surface import VolSurface
from engine.quote_engine import (
    QuoteEngine,
    QuoteEngineConfig,
    _DEFAULT_QUOTE_ENGINE_CONFIG,
    _QUOTE_ENGINE_CONFIGS,
    quote_engine_config_for,
)


@pytest.fixture
def quote_engine() -> QuoteEngine:
    """Real engine; min/max caps wide so we can see raw spread effects."""
    return QuoteEngine(
        vol_surface=VolSurface(),
        base_spread_pct=0.012,
        k_vol=0.5,
        k_inventory=0.3,
        k_oi=0.2,
        k_funding=0.3,
        min_spread_pct=0.0,
        max_spread_pct=1.0,
    )


# ── Item 3: funding-rate term ──


class TestFundingRateWidensSpread:
    def test_zero_funding_no_widening(self, quote_engine):
        """Baseline: zero funding rate doesn't contribute to the spread."""
        spread = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=0.0,
        )
        # We don't assert the absolute value; we'll compare to non-zero below.
        assert spread > 0

    def test_positive_funding_widens_spread(self, quote_engine):
        baseline = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=0.0,
        )
        # 2% of fair value per hour — moderate stress
        with_funding = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=2.0,  # |fr| / fair_value = 0.02
        )
        assert with_funding > baseline

    def test_negative_funding_same_effect_as_positive(self, quote_engine):
        """Spread uses |funding_rate|, so direction doesn't matter — only
        magnitude. Helps when the protocol is on the wrong side of either
        direction."""
        positive = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=2.0,
        )
        negative = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=-2.0,
        )
        assert positive == pytest.approx(negative)

    def test_funding_intensity_caps_at_threshold(self, quote_engine):
        """|fr / fair_value| beyond _FUNDING_INTENSITY_CAP saturates the
        widening. Prevents pathologically high funding from blowing the
        spread to the moon."""
        cap = quote_engine._FUNDING_INTENSITY_CAP
        # At the cap (5% of fair value).
        at_cap_fr = cap * 100.0
        at_cap = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=at_cap_fr,
        )
        # 100x the cap.
        beyond = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL, asset="BTC",
            funding_rate_hourly=at_cap_fr * 100,
        )
        assert beyond == pytest.approx(at_cap), (
            "Funding-rate widening must saturate at the intensity cap."
        )

    def test_quote_passes_computed_funding_into_spread(self, quote_engine):
        """End-to-end: the public quote() must compute fr from price and
        pass it into _compute_spread, not zero. Verify by patching
        _compute_spread to record what it received."""
        captured: dict[str, float] = {}
        original = quote_engine._compute_spread

        def recording_compute_spread(*args, **kwargs):
            captured["funding_rate_hourly"] = kwargs.get("funding_rate_hourly", 0.0)
            return original(*args, **kwargs)

        quote_engine._compute_spread = recording_compute_spread  # type: ignore
        q = quote_engine.quote(
            asset="BTC", strike=100_000.0, spot=100_000.0,
            option_type=OptionType.CALL,
        )

        # The fr passed in must equal the fr returned in the quote.
        assert "funding_rate_hourly" in captured
        # The captured fr should match q.funding_rate_hourly to a few decimals.
        # (q's value is rounded, captured is raw — allow tolerance.)
        assert abs(captured["funding_rate_hourly"] - q.funding_rate_hourly) < 0.01


# ── Item 4: per-asset config ──


class TestQuoteEngineConfigRegistry:
    def test_default_config_matches_btc_history(self):
        cfg = QuoteEngineConfig()
        assert cfg.base_spread_pct == 0.012
        assert cfg.k_vol == 0.5
        assert cfg.k_inventory == 0.3
        assert cfg.k_oi == 0.2
        assert cfg.k_funding == 0.3
        assert cfg.min_spread_pct == 0.005
        assert cfg.max_spread_pct == 0.05

    @pytest.mark.parametrize("symbol", ["BTC", "ETH", "SOL", "HYPE"])
    def test_active_symbols_have_registry_entries(self, symbol):
        """Every symbol in the active list must have an entry — keeps
        explicit which assets have been considered. New symbols appearing
        in production without a corresponding registry entry will fall
        back to the constructor's defaults, which is fine but should be
        deliberate."""
        cfg = quote_engine_config_for(symbol)
        # Today they all share BTC defaults; this assertion will need
        # updating when ETH/SOL/HYPE get their own calibration.
        assert cfg == _DEFAULT_QUOTE_ENGINE_CONFIG

    def test_unknown_symbol_falls_back_to_default(self):
        cfg = quote_engine_config_for("DOGE")
        assert cfg == _DEFAULT_QUOTE_ENGINE_CONFIG

    def test_config_is_frozen(self):
        cfg = QuoteEngineConfig()
        with pytest.raises(Exception):
            cfg.base_spread_pct = 999.0  # type: ignore[misc]


class TestPerAssetConfigOverride:
    """When a registry entry differs from the default, the affected
    asset's spread changes, but other assets are unaffected."""

    def test_registry_override_changes_spread_for_that_asset_only(
        self, quote_engine, monkeypatch,
    ):
        # Save the current BTC entry for restoration.
        wide_config = QuoteEngineConfig(
            base_spread_pct=0.05,  # 5x wider
            k_vol=0.5, k_inventory=0.3, k_oi=0.2, k_funding=0.3,
            min_spread_pct=0.005, max_spread_pct=0.5,
        )

        # Patch the registry so SOL has the wide config; BTC unchanged.
        patched = dict(_QUOTE_ENGINE_CONFIGS)
        patched["SOL"] = wide_config
        monkeypatch.setattr(
            "engine.quote_engine._QUOTE_ENGINE_CONFIGS", patched,
        )

        btc_spread = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100.0, spot=100.0,
            option_type=OptionType.CALL, asset="BTC",
        )
        sol_spread = quote_engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100.0, spot=100.0,
            option_type=OptionType.CALL, asset="SOL",
        )

        assert sol_spread > btc_spread, (
            "SOL with wider base_spread_pct should produce a larger "
            "spread than BTC at the same inputs."
        )

    def test_unknown_asset_uses_constructor_fallback(self, monkeypatch):
        """Build a QuoteEngine with non-default constructor params.
        For an asset NOT in the registry, those params should apply."""
        engine = QuoteEngine(
            vol_surface=VolSurface(),
            base_spread_pct=0.04,  # 4% baseline (high)
            k_vol=0.5, k_inventory=0.3, k_oi=0.2, k_funding=0.3,
            min_spread_pct=0.005, max_spread_pct=0.5,
        )

        # Patch the registry to be empty so all assets fall through.
        monkeypatch.setattr(
            "engine.quote_engine._QUOTE_ENGINE_CONFIGS", {},
        )

        spread = engine._compute_spread(
            fair_value=100.0, sigma=0.5, strike=100.0, spot=100.0,
            option_type=OptionType.CALL, asset="FAKE_ASSET",
        )
        # With base=0.04 and no other adjustments, spread should be ~4%
        # before otm_adj. Since strike=spot, otm_adj=0. So ~0.04.
        assert spread == pytest.approx(0.04, abs=0.001), (
            f"Expected ~4% spread from constructor fallback, got {spread}"
        )


class TestSourceContracts:
    def test_compute_spread_resolves_config(self):
        src = inspect.getsource(QuoteEngine._compute_spread)
        assert "_resolve_config" in src or "self._resolve_config" in src, (
            "_compute_spread must look up per-asset config via "
            "_resolve_config (audit fix item 4)."
        )

    def test_compute_spread_includes_funding_term(self):
        src = inspect.getsource(QuoteEngine._compute_spread)
        assert "fund_adj" in src
        assert "funding_rate_hourly" in src

    def test_quote_passes_funding_into_spread(self):
        src = inspect.getsource(QuoteEngine.quote)
        assert "funding_rate_hourly" in src or "fr" in src
        # Funding must be computed BEFORE _compute_spread is called.
        fr_idx = src.find("fr = funding_rate(")
        spread_idx = src.find("_compute_spread")
        assert fr_idx > 0 and spread_idx > 0
        assert fr_idx < spread_idx, (
            "Funding rate must be computed before the spread call so "
            "the spread can use it."
        )

    def test_quote_engine_config_is_frozen_dataclass(self):
        """Per-asset config should be a frozen dataclass, not a plain dict
        — communicates the contract that it's a static knob, not runtime
        state."""
        # Try to mutate an instance.
        with pytest.raises(Exception):
            QuoteEngineConfig().base_spread_pct = 999.0  # type: ignore[misc]
