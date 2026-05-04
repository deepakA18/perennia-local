"""Per-asset VolSurface config registry + factory.

The plumbing: every active asset's surface is built from a VolSurfaceConfig
keyed by symbol. Today every asset inherits BTC defaults — calibration is
deferred to a follow-up. These tests pin:

  - The factory yields BTC-equivalent surfaces for every active symbol
    (regression guard so we don't accidentally drift behavior during the
    refactor).
  - VolSurface() and VolSurface.from_config(VolSurfaceConfig()) produce
    surfaces with the same effective params (default-config invariant).
  - Custom configs flow through to the resulting surface.
  - Unknown symbols fall back to defaults rather than raising.
  - The `seed_variance` param actually reaches the EWMA (subtle: it's on
    EWMAVol, not VolSurface — easy to wire incorrectly).
"""

from __future__ import annotations

import pytest

from core.vol_surface import (
    VolSurface,
    VolSurfaceConfig,
    vol_surface_config_for,
    vol_surface_for_symbol,
)


# Active symbols in production today (api/deps.py:174). Pinned here so a
# new asset added without a corresponding test is caught.
_ACTIVE_SYMBOLS = ("BTC", "ETH", "SOL", "HYPE")


def _surface_params(s: VolSurface) -> dict[str, float]:
    """Effective tunable parameters of a surface (the ones in VolSurfaceConfig)."""
    return {
        "structural_skew": s.structural_skew,
        "vol_floor": s.vol_floor,
        "seed_variance": s.ewma.seed_variance,
        "smile_sensitivity": s._smile_sensitivity,
    }


class TestDefaultConfigInvariant:
    """A no-arg VolSurface and a from_config(VolSurfaceConfig()) surface
    must have identical effective params. If they drift, either the dataclass
    defaults moved or the factory got out of sync."""

    def test_bare_construction_matches_default_config_factory(self):
        bare = VolSurface()
        from_default = VolSurface.from_config(VolSurfaceConfig())
        assert _surface_params(bare) == _surface_params(from_default)

    def test_default_config_values_match_btc_history(self):
        # BTC's historical calibration. Pinning these as constants — if they
        # change you have to update both this test and the docs / commit msg.
        cfg = VolSurfaceConfig()
        assert cfg.structural_skew == -0.50
        assert cfg.vol_floor == 0.40
        assert cfg.seed_variance == 0.1225
        assert cfg.smile_sensitivity == 4.0


class TestPerAssetRegistry:
    """All active symbols today share BTC defaults — explicit by design.
    When ETH/SOL/HYPE get their own calibration, these assertions must be
    updated to reflect the new per-asset values."""

    @pytest.mark.parametrize("symbol", _ACTIVE_SYMBOLS)
    def test_every_active_symbol_currently_uses_btc_defaults(self, symbol):
        cfg = vol_surface_config_for(symbol)
        assert cfg == VolSurfaceConfig()

    @pytest.mark.parametrize("symbol", _ACTIVE_SYMBOLS)
    def test_factory_produces_btc_equivalent_surface(self, symbol):
        surface = vol_surface_for_symbol(symbol)
        baseline = VolSurface()
        assert _surface_params(surface) == _surface_params(baseline)

    def test_unknown_symbol_falls_back_to_default(self):
        # Anything not in the registry should still produce a usable
        # surface, not raise — a deploy adding a new symbol shouldn't break
        # before the calibration entry lands.
        cfg = vol_surface_config_for("DOGE")
        assert cfg == VolSurfaceConfig()

        surface = vol_surface_for_symbol("WIF")
        assert _surface_params(surface) == _surface_params(VolSurface())


class TestCustomConfigFlowsThrough:
    """Every configurable param actually shapes the resulting surface — not
    silently dropped on the floor by from_config."""

    def test_structural_skew_propagates(self):
        cfg = VolSurfaceConfig(structural_skew=-0.30)
        s = VolSurface.from_config(cfg)
        assert s.structural_skew == -0.30

    def test_vol_floor_propagates(self):
        cfg = VolSurfaceConfig(vol_floor=0.55)
        s = VolSurface.from_config(cfg)
        assert s.vol_floor == 0.55

    def test_seed_variance_reaches_ewma(self):
        # Subtle: seed_variance lives on EWMAVol, not VolSurface. Verify it
        # actually got wired into the embedded EWMA.
        cfg = VolSurfaceConfig(seed_variance=0.36)
        s = VolSurface.from_config(cfg)
        assert s.ewma.seed_variance == 0.36

    def test_smile_sensitivity_propagates(self):
        # Subtle: _smile_sensitivity is `init=False` so it requires post-
        # construction assignment.
        cfg = VolSurfaceConfig(smile_sensitivity=2.5)
        s = VolSurface.from_config(cfg)
        assert s._smile_sensitivity == 2.5

    def test_full_custom_config_round_trips(self):
        cfg = VolSurfaceConfig(
            structural_skew=-0.25,
            vol_floor=0.75,
            seed_variance=0.36,
            smile_sensitivity=2.5,
        )
        s = VolSurface.from_config(cfg)
        assert _surface_params(s) == {
            "structural_skew": -0.25,
            "vol_floor": 0.75,
            "seed_variance": 0.36,
            "smile_sensitivity": 2.5,
        }


class TestConfigImmutability:
    """VolSurfaceConfig is intended to be a static knob, not runtime state."""

    def test_config_is_frozen(self):
        cfg = VolSurfaceConfig()
        with pytest.raises(Exception):  # FrozenInstanceError or similar
            cfg.structural_skew = -0.99  # type: ignore[misc]

    def test_two_surfaces_built_from_same_config_are_independent(self):
        # Even when sharing the same VolSurfaceConfig reference (as the
        # registry does today), each VolSurface must be its own EWMA,
        # external-IV cache, etc. Mutating one must not affect the other.
        cfg = vol_surface_config_for("BTC")
        a = VolSurface.from_config(cfg)
        b = VolSurface.from_config(cfg)
        assert a is not b
        assert a.ewma is not b.ewma

        a.update_open_interest(call_oi=10.0, put_oi=5.0)
        assert b._call_oi == 0.0  # b unaffected


class TestComponentsIntegration:
    """End-to-end smoke through Components._get_vol_surface (the actual
    production call site). Avoids the rest of Components init by going
    direct."""

    def test_components_factory_returns_per_asset_btc_equivalent_surfaces(self):
        from api.deps import Components

        comp = Components()
        baseline = _surface_params(VolSurface())
        for symbol in _ACTIVE_SYMBOLS:
            assert _surface_params(comp._get_vol_surface(symbol)) == baseline

    def test_components_caches_per_symbol(self):
        from api.deps import Components

        comp = Components()
        a = comp._get_vol_surface("BTC")
        b = comp._get_vol_surface("BTC")
        assert a is b  # cached
        c = comp._get_vol_surface("ETH")
        assert c is not a  # different asset, different surface
