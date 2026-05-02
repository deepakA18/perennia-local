"""Pure-function tests for _blend_vol — outlier-mitigated vol blending."""

import math

import pytest

from core.vol_surface import _blend_vol


class TestBlendVolAgreement:
    def test_equal_sources_returns_same_value(self):
        assert _blend_vol(internal=0.6, external=0.6, max_ratio=2.0) == 0.6

    def test_close_agreement_50_50(self):
        # Both sources reasonable; blend is the simple average.
        result = _blend_vol(internal=0.6, external=0.65, max_ratio=2.0)
        assert math.isclose(result, 0.625, abs_tol=1e-12)


class TestBlendVolMildDisagreementInsideBand:
    def test_external_higher_inside_band(self):
        # internal=0.6, external=0.9, k=2 → band [0.3, 1.2]; 0.9 is inside, no clamp.
        result = _blend_vol(internal=0.6, external=0.9, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_lower_inside_band(self):
        # internal=0.6, external=0.4, k=2 → band [0.3, 1.2]; 0.4 is inside.
        result = _blend_vol(internal=0.6, external=0.4, max_ratio=2.0)
        assert math.isclose(result, 0.5, abs_tol=1e-12)


class TestBlendVolBoundaryCases:
    def test_external_exactly_at_upper_band_no_clamp(self):
        # internal=0.5, external=1.0 (= internal*k for k=2); blend = 0.75.
        result = _blend_vol(internal=0.5, external=1.0, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_just_above_upper_band_clamps(self):
        # internal=0.5, external=1.001 → clamped to 1.0 → blend = 0.75.
        result = _blend_vol(internal=0.5, external=1.001, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_exactly_at_lower_band_no_clamp(self):
        # internal=0.5, external=0.25 (= internal/k); blend = 0.375.
        result = _blend_vol(internal=0.5, external=0.25, max_ratio=2.0)
        assert math.isclose(result, 0.375, abs_tol=1e-12)


class TestBlendVolExtremePoisoning:
    def test_external_poisoned_high(self):
        # internal=0.5, external=10.0 → clamped to 1.0 (= internal*2) → blend = 0.75.
        result = _blend_vol(internal=0.5, external=10.0, max_ratio=2.0)
        assert math.isclose(result, 0.75, abs_tol=1e-12)

    def test_external_poisoned_low(self):
        # internal=0.5, external=0.001 → clamped to 0.25 (= internal/2) → blend = 0.375.
        result = _blend_vol(internal=0.5, external=0.001, max_ratio=2.0)
        assert math.isclose(result, 0.375, abs_tol=1e-12)


class TestBlendVolEdgeCases:
    def test_internal_zero_returns_external(self):
        # No internal anchor; pass through external (clamped at 0).
        assert _blend_vol(internal=0.0, external=0.5, max_ratio=2.0) == 0.5

    def test_internal_zero_external_negative(self):
        assert _blend_vol(internal=0.0, external=-1.0, max_ratio=2.0) == 0.0

    def test_max_ratio_one_collapses_to_internal(self):
        # max_ratio=1 ⇒ band = [internal, internal] ⇒ external clamped to internal
        # ⇒ blend = internal. Useful when you fully distrust external.
        result = _blend_vol(internal=0.6, external=10.0, max_ratio=1.0)
        assert math.isclose(result, 0.6, abs_tol=1e-12)


class TestBlendVolWorstCaseBound:
    """Property test: regardless of how poisoned external is, the blend is
    bounded by internal × [(1+1/k)/2, (1+k)/2]."""

    @pytest.mark.parametrize("internal", [0.1, 0.5, 1.0, 2.0])
    @pytest.mark.parametrize("external", [0.0, 1e-10, 0.001, 100.0, 1e10])
    @pytest.mark.parametrize("max_ratio", [1.5, 2.0, 3.0])
    def test_bounded_blend(self, internal, external, max_ratio):
        result = _blend_vol(
            internal=internal, external=external, max_ratio=max_ratio,
        )
        lo_bound = internal * (1.0 + 1.0 / max_ratio) / 2.0
        hi_bound = internal * (1.0 + max_ratio) / 2.0
        assert lo_bound - 1e-12 <= result <= hi_bound + 1e-12, (
            f"internal={internal} external={external} max_ratio={max_ratio} "
            f"result={result} not in [{lo_bound}, {hi_bound}]"
        )
