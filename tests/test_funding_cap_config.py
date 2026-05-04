"""Per-env resolution of the funding-rate cap in api.lib.config.Settings.

Covers:
  - Testnet PACIFICA_API_URL → 50 bps default.
  - Mainnet PACIFICA_API_URL → 15 bps default.
  - Explicit MAX_FUNDING_RATE_BPS_PER_HOUR env var wins on either side.
  - get_settings() propagates the resolved value into os.environ so
    core/everlasting.py picks it up without importing from api/.
  - get_settings() never clobbers an explicit override.
"""

from __future__ import annotations

import math
import os

import pytest

from api.lib.config import Settings, get_settings
from core.everlasting import funding_rate
from core.types import OptionType


@pytest.fixture(autouse=True)
def _clear_settings_cache_and_env(monkeypatch):
    """Each test starts with a clean cache and no funding-cap env leakage."""
    get_settings.cache_clear()
    monkeypatch.delenv("MAX_FUNDING_RATE_BPS_PER_HOUR", raising=False)
    yield
    get_settings.cache_clear()


class TestPerEnvDefaults:
    def test_testnet_url_resolves_to_50_bps(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")
        s = Settings()
        assert s.MAX_FUNDING_RATE_BPS_PER_HOUR == 50.0

    def test_mainnet_url_resolves_to_15_bps(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://api.pacifica.fi/api/v1")
        s = Settings()
        assert s.MAX_FUNDING_RATE_BPS_PER_HOUR == 15.0

    def test_explicit_override_wins_on_testnet(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "7")
        s = Settings()
        assert s.MAX_FUNDING_RATE_BPS_PER_HOUR == 7.0

    def test_explicit_override_wins_on_mainnet(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://api.pacifica.fi/api/v1")
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "25")
        s = Settings()
        assert s.MAX_FUNDING_RATE_BPS_PER_HOUR == 25.0

    def test_zero_is_a_valid_explicit_value(self, monkeypatch):
        # 0 = "no funding ever". Operators should be able to pick this without
        # the sentinel kicking in.
        monkeypatch.setenv("PACIFICA_API_URL", "https://api.pacifica.fi/api/v1")
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "0")
        s = Settings()
        assert s.MAX_FUNDING_RATE_BPS_PER_HOUR == 0.0


class TestEnvPropagation:
    def test_get_settings_writes_resolved_default_to_env(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://api.pacifica.fi/api/v1")
        # Sanity: env unset before get_settings runs (autouse fixture clears it).
        assert "MAX_FUNDING_RATE_BPS_PER_HOUR" not in os.environ

        get_settings()

        assert os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR") == "15.0"

    def test_get_settings_does_not_clobber_explicit_value(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")
        monkeypatch.setenv("MAX_FUNDING_RATE_BPS_PER_HOUR", "7")

        get_settings()

        assert os.environ.get("MAX_FUNDING_RATE_BPS_PER_HOUR") == "7"

    def test_funding_rate_picks_up_propagated_mainnet_default(self, monkeypatch):
        # End-to-end: app boot path on mainnet → core/everlasting reads 15 bps.
        monkeypatch.setenv("PACIFICA_API_URL", "https://api.pacifica.fi/api/v1")
        get_settings()

        # Cap = 0.0015 × 100_000 = 150. Raw rate from huge mark dwarfs the cap.
        rate = funding_rate(
            mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL
        )
        assert math.isclose(rate, 150.0, abs_tol=1e-9)

    def test_funding_rate_picks_up_propagated_testnet_default(self, monkeypatch):
        monkeypatch.setenv("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")
        get_settings()

        # Cap = 0.005 × 100_000 = 500.
        rate = funding_rate(
            mark=1_000_000.0, S=100_000.0, K=100_000.0, option_type=OptionType.CALL
        )
        assert math.isclose(rate, 500.0, abs_tol=1e-9)
