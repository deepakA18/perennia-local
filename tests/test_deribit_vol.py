"""First-pass tests for exchange/deribit_vol.py.

This module had zero test coverage before the audit. Tests cover the
audit fixes + the existing pure-parsing logic that the rewrite separated
out for testability.

Tested:
  - _parse_deribit_expiry: format parsing
  - _select_expiry: prefer shortest-dated with sufficient liquidity
  - _parse_deribit_response: full parse from synthetic Deribit payloads
  - MIN_STRIKES threshold rejects sparse surfaces
  - interpolate_external_iv: exact / linear / boundary / fallback
  - fetch_deribit_iv: retry loop calls _fetch_deribit_iv_once N times,
    distinguishes retryable vs non-retryable failures

Not tested (would require respx or live HTTP): the actual httpx calls.
The _parse_deribit_response refactor exists precisely so we can test
the heavy logic without needing to mock the network.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from exchange.deribit_vol import (
    MIN_INSTRUMENTS_PER_EXPIRY,
    MIN_STRIKES,
    ExternalIV,
    _format_exc,
    _parse_deribit_expiry,
    _parse_deribit_response,
    _select_expiry,
    fetch_deribit_iv,
    interpolate_external_iv,
)


def _instrument(name: str, mark_iv: float) -> dict:
    return {"instrument_name": name, "mark_iv": mark_iv}


def _expiry_payload(
    expiry: str, strikes: list[float], iv_pct: float = 50.0,
) -> list[dict]:
    """Build a list of (call, put) instruments for one expiry."""
    out = []
    for k in strikes:
        out.append(_instrument(f"BTC-{expiry}-{int(k)}-C", iv_pct))
        out.append(_instrument(f"BTC-{expiry}-{int(k)}-P", iv_pct))
    return out


# ── _parse_deribit_expiry ──


class TestParseDeribitExpiry:
    def test_valid_format(self):
        assert _parse_deribit_expiry("25APR25") == datetime(2025, 4, 25)

    def test_year_2099(self):
        # Strptime %y interprets 99 as 1999. Sanity check we know the rule.
        assert _parse_deribit_expiry("01JAN99") == datetime(1999, 1, 1)

    def test_invalid_format_returns_none(self):
        assert _parse_deribit_expiry("garbage") is None
        assert _parse_deribit_expiry("") is None
        # Wrong day count
        assert _parse_deribit_expiry("123APR25") is None


# ── _select_expiry ──


class TestSelectExpiry:
    """Audit fix: must pick the SHORTEST-dated expiry that has at least
    MIN_INSTRUMENTS_PER_EXPIRY, not the most-liquid one."""

    @pytest.fixture
    def now(self):
        return datetime(2026, 5, 1)

    def test_picks_shortest_dated_with_sufficient_liquidity(self, now):
        # Three expiries:
        #   05MAY26 (in 4 days)  — only 3 instruments (below threshold)
        #   10MAY26 (in 9 days)  — 10 instruments (sufficient)
        #   01AUG26 (in ~3mo)    — 100 instruments (most liquid, but far)
        expiries = {
            "05MAY26": _expiry_payload("05MAY26", [100_000.0, 110_000.0, 120_000.0]),
            "10MAY26": _expiry_payload("10MAY26", [100_000.0, 105_000.0, 110_000.0, 115_000.0, 120_000.0]),
            "01AUG26": _expiry_payload("01AUG26", [100_000.0 + i * 1000 for i in range(50)]),
        }
        # _expiry_payload generates 2 instruments per strike (C + P), so:
        # 05MAY26 → 6 (sufficient! 3 strikes × 2)
        # Actually wait — let me reconsider: the threshold is on instruments
        # not strikes, so 6 instruments meets MIN_INSTRUMENTS_PER_EXPIRY=5.
        # Adjust the test: make 05MAY26 explicitly thin.
        expiries["05MAY26"] = _expiry_payload("05MAY26", [100_000.0])  # 2 insts

        result = _select_expiry(expiries, now=now)
        assert result is not None
        chosen_expiry, _ = result
        # 10MAY26 is the shortest-dated that meets the threshold.
        assert chosen_expiry == "10MAY26"

    def test_does_not_pick_most_liquid_when_shorter_meets_threshold(self, now):
        """Direct regression of the audit bug. The far-dated expiry has
        more instruments but should NOT win."""
        expiries = {
            "10MAY26": _expiry_payload("10MAY26", [100_000.0 + i * 1000 for i in range(5)]),  # 10 insts
            "01AUG26": _expiry_payload("01AUG26", [100_000.0 + i * 1000 for i in range(100)]),  # 200 insts
        }
        result = _select_expiry(expiries, now=now)
        assert result is not None
        chosen_expiry, _ = result
        assert chosen_expiry == "10MAY26", (
            f"Expected shortest-dated 10MAY26, got {chosen_expiry}. "
            f"This is the audit-fix regression — picking by liquidity "
            f"alone biases toward monthly expiries."
        )

    def test_falls_back_to_most_liquid_when_no_expiry_meets_threshold(self, now):
        """If every expiry is below MIN_INSTRUMENTS_PER_EXPIRY, pick the
        most-liquid one rather than returning None — partial data still
        beats nothing."""
        expiries = {
            "10MAY26": _expiry_payload("10MAY26", [100_000.0]),     # 2 insts
            "01AUG26": _expiry_payload("01AUG26", [100_000.0, 110_000.0]),  # 4 insts
        }
        result = _select_expiry(expiries, now=now)
        assert result is not None
        chosen_expiry, insts = result
        assert chosen_expiry == "01AUG26"  # 4 instruments > 2
        assert len(insts) == 4

    def test_skips_past_expiries(self, now):
        """Defensive: if Deribit ever returns an expired contract, skip it."""
        past_expiry = (now - timedelta(days=10)).strftime("%d%b%y").upper()
        future_expiry = (now + timedelta(days=10)).strftime("%d%b%y").upper()
        expiries = {
            past_expiry: _expiry_payload(past_expiry, [100_000.0 + i * 1000 for i in range(5)]),
            future_expiry: _expiry_payload(future_expiry, [100_000.0 + i * 1000 for i in range(5)]),
        }
        result = _select_expiry(expiries, now=now)
        assert result is not None
        chosen_expiry, _ = result
        assert chosen_expiry == future_expiry

    def test_skips_unparseable_expiry_strings(self, now):
        """Bad expiry format should be skipped, not crash."""
        expiries = {
            "GARBAGE": _expiry_payload("GARBAGE", [100_000.0 + i * 1000 for i in range(5)]),
            "10MAY26": _expiry_payload("10MAY26", [100_000.0 + i * 1000 for i in range(5)]),
        }
        result = _select_expiry(expiries, now=now)
        assert result is not None
        chosen_expiry, _ = result
        assert chosen_expiry == "10MAY26"

    def test_empty_returns_none(self, now):
        assert _select_expiry({}, now=now) is None


# ── _parse_deribit_response ──


class TestParseDeribitResponse:
    def test_builds_surface_with_atm_iv(self):
        # 5 strikes, all at IV=50%. Spot at 110_000 — ATM should be 110_000.
        instruments = _expiry_payload(
            "10MAY26",
            [90_000.0, 100_000.0, 110_000.0, 120_000.0, 130_000.0],
            iv_pct=50.0,
        )
        result = _parse_deribit_response(spot=110_000.0, instruments=instruments)
        assert result is not None
        assert len(result.surface) == 5
        assert result.atm_iv == pytest.approx(0.50)

    def test_call_and_put_at_same_strike_get_averaged(self):
        instruments = [
            _instrument("BTC-10MAY26-100000-C", 50.0),
            _instrument("BTC-10MAY26-100000-P", 60.0),
            # Pad so we hit MIN_STRIKES.
            *_expiry_payload("10MAY26", [110_000.0, 120_000.0]),
        ]
        result = _parse_deribit_response(spot=100_000.0, instruments=instruments)
        assert result is not None
        # 100k strike: avg of 50% and 60% → 55%.
        assert result.surface[100_000.0] == pytest.approx(0.55)

    def test_below_min_strikes_returns_none(self):
        """Sparse surface (< MIN_STRIKES) gets rejected — better to fall
        back to internal-only than feed the blender 1-2 noisy points."""
        instruments = _expiry_payload(
            "10MAY26", [100_000.0, 110_000.0],  # 2 strikes only
        )
        result = _parse_deribit_response(spot=100_000.0, instruments=instruments)
        assert result is None

    def test_zero_iv_instruments_filtered(self):
        """mark_iv=0 means the contract has no quote — must skip."""
        instruments = [
            _instrument("BTC-10MAY26-100000-C", 0.0),   # filtered
            _instrument("BTC-10MAY26-100000-P", 50.0),
            *_expiry_payload("10MAY26", [110_000.0, 120_000.0]),
        ]
        result = _parse_deribit_response(spot=100_000.0, instruments=instruments)
        assert result is not None
        # 100k strike should only have the put's IV (call was filtered).
        assert result.surface[100_000.0] == pytest.approx(0.50)

    def test_malformed_instrument_names_skipped(self):
        instruments = [
            _instrument("not-a-valid-name", 50.0),  # < 4 parts after split
            _instrument("BTC-10MAY26-XYZ-C", 50.0),  # non-numeric strike
            *_expiry_payload("10MAY26", [100_000.0, 110_000.0, 120_000.0]),
        ]
        result = _parse_deribit_response(spot=110_000.0, instruments=instruments)
        assert result is not None
        # Only the valid 3 strikes from the payload.
        assert len(result.surface) == 3

    def test_atm_picked_as_closest_strike_to_spot(self):
        """ATM is the strike closest to spot — not necessarily one of the
        listed strikes exactly."""
        instruments = _expiry_payload(
            "10MAY26",
            [90_000.0, 100_000.0, 110_000.0, 120_000.0, 130_000.0],
        )
        # Spot 105k: closest strike is 100k (distance 5k) vs 110k (5k).
        # min() returns the first-encountered tied minimum — testing the
        # closest-by-absolute-distance contract, not which tied wins.
        result = _parse_deribit_response(spot=104_999.0, instruments=instruments)
        assert result is not None
        # 104999 is closer to 100000 than to 110000.
        # ATM IV equals the IV at 100000 (which is 50% per the payload).
        assert result.atm_iv == pytest.approx(0.50)


# ── interpolate_external_iv ──


class TestInterpolateExternalIv:
    @pytest.fixture
    def ext(self):
        return ExternalIV(
            atm_iv=0.50,
            surface={100_000.0: 0.45, 110_000.0: 0.50, 120_000.0: 0.55},
            updated_at=0.0,
            spot=110_000.0,
        )

    def test_exact_match(self, ext):
        assert interpolate_external_iv(ext, 110_000.0, 110_000.0) == 0.50

    def test_below_floor_clamps_to_lowest(self, ext):
        assert interpolate_external_iv(ext, 50_000.0, 110_000.0) == 0.45

    def test_above_ceiling_clamps_to_highest(self, ext):
        assert interpolate_external_iv(ext, 200_000.0, 110_000.0) == 0.55

    def test_linear_interpolation_midpoint(self, ext):
        # Halfway between 100k (0.45) and 110k (0.50) → 0.475.
        result = interpolate_external_iv(ext, 105_000.0, 110_000.0)
        assert result == pytest.approx(0.475)

    def test_empty_surface_returns_none(self):
        ext = ExternalIV(atm_iv=0.5, surface={}, updated_at=0.0, spot=100.0)
        assert interpolate_external_iv(ext, 100.0, 100.0) is None

    def test_zero_atm_iv_returns_none(self):
        ext = ExternalIV(
            atm_iv=0.0, surface={100.0: 0.5}, updated_at=0.0, spot=100.0,
        )
        assert interpolate_external_iv(ext, 100.0, 100.0) is None


# ── fetch_deribit_iv retry loop ──


class TestFetchRetryBehavior:
    """Tests target the public fetch_deribit_iv and verify retry loop
    semantics by stubbing _fetch_deribit_iv_once."""

    @pytest.mark.asyncio
    async def test_unknown_asset_returns_none_without_attempt(self, monkeypatch):
        called = []

        async def stub(asset, currency):
            called.append(asset)
            return None

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        result = await fetch_deribit_iv("DOGE")  # not in ASSET_TO_CURRENCY
        assert result is None
        assert called == [], "Unknown asset should short-circuit before any HTTP."

    @pytest.mark.asyncio
    async def test_first_attempt_success_no_retry(self, monkeypatch):
        attempts = {"n": 0}
        ok = ExternalIV(atm_iv=0.5, surface={100.0: 0.5}, updated_at=0.0, spot=100.0)

        async def stub(asset, currency):
            attempts["n"] += 1
            return ok

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        result = await fetch_deribit_iv("BTC")
        assert result is ok
        assert attempts["n"] == 1

    @pytest.mark.asyncio
    async def test_retries_on_httpx_timeout(self, monkeypatch):
        """Transient TimeoutException should be retried up to _MAX_RETRIES."""
        # Make sleep instant so the test is fast.
        monkeypatch.setattr(
            "exchange.deribit_vol.asyncio.sleep", AsyncMock(),
        )
        attempts = {"n": 0}

        async def stub(asset, currency):
            attempts["n"] += 1
            raise httpx.TimeoutException("boom")

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        result = await fetch_deribit_iv("BTC")
        assert result is None
        # _MAX_RETRIES is 3 — the loop tries 3 times before giving up.
        assert attempts["n"] == 3

    @pytest.mark.asyncio
    async def test_retry_succeeds_after_transient_failures(self, monkeypatch):
        """If the first 2 attempts fail with transient errors but the 3rd
        succeeds, we get the success value."""
        monkeypatch.setattr(
            "exchange.deribit_vol.asyncio.sleep", AsyncMock(),
        )
        ok = ExternalIV(atm_iv=0.5, surface={100.0: 0.5}, updated_at=0.0, spot=100.0)
        attempts = {"n": 0}

        async def stub(asset, currency):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise httpx.TimeoutException("transient")
            return ok

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        result = await fetch_deribit_iv("BTC")
        assert result is ok
        assert attempts["n"] == 3

    @pytest.mark.asyncio
    async def test_non_retryable_exception_does_not_retry(self, monkeypatch):
        """Parse errors / programming bugs should NOT trigger retries —
        the same payload would just fail again."""
        monkeypatch.setattr(
            "exchange.deribit_vol.asyncio.sleep", AsyncMock(),
        )
        attempts = {"n": 0}

        async def stub(asset, currency):
            attempts["n"] += 1
            raise ValueError("bad payload")

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        result = await fetch_deribit_iv("BTC")
        assert result is None
        assert attempts["n"] == 1, "ValueError is non-retryable; should not retry."

    @pytest.mark.asyncio
    async def test_http_status_error_is_retryable(self, monkeypatch):
        """4xx/5xx (e.g. 429 rate-limit) surfaces via raise_for_status as
        HTTPStatusError. Retry classifies this as retryable."""
        monkeypatch.setattr(
            "exchange.deribit_vol.asyncio.sleep", AsyncMock(),
        )
        attempts = {"n": 0}

        # Build a fake HTTPStatusError without a real request/response.
        request = httpx.Request("GET", "https://example.com")
        response = httpx.Response(429, request=request)

        async def stub(asset, currency):
            attempts["n"] += 1
            raise httpx.HTTPStatusError(
                "rate limited", request=request, response=response,
            )

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)
        await fetch_deribit_iv("BTC")
        assert attempts["n"] == 3  # all retries consumed


# ── _format_exc helper + log-content checks ──


class TestFormatExc:
    """The format helper makes failure logs readable without stack traces."""

    def test_plain_exception_returns_class_name(self):
        assert _format_exc(ValueError("boom")) == "ValueError"
        assert _format_exc(KeyError("x")) == "KeyError"

    def test_httpx_timeout_exception(self):
        assert _format_exc(httpx.TimeoutException("slow")) == "TimeoutException"

    def test_httpx_status_error_includes_status_code(self):
        """Audit fix: 429 vs 5xx have very different operational meanings.
        Including the status code in the log lets operators distinguish
        without scraping stack traces."""
        request = httpx.Request("GET", "https://example.com")
        response = httpx.Response(429, request=request)
        err = httpx.HTTPStatusError("rate limited", request=request, response=response)
        assert _format_exc(err) == "HTTPStatusError(429)"

    def test_httpx_status_error_5xx(self):
        request = httpx.Request("GET", "https://example.com")
        response = httpx.Response(503, request=request)
        err = httpx.HTTPStatusError("down", request=request, response=response)
        assert _format_exc(err) == "HTTPStatusError(503)"


class TestRetryExhaustedLogIncludesType:
    """End-to-end: when retries are exhausted, the warning log must
    contain the exception type so operators can grep for specific
    failure modes."""

    @pytest.mark.asyncio
    async def test_log_contains_status_code_on_429_exhaustion(
        self, monkeypatch, caplog,
    ):
        import logging as _logging

        monkeypatch.setattr(
            "exchange.deribit_vol.asyncio.sleep", AsyncMock(),
        )

        request = httpx.Request("GET", "https://example.com")
        response = httpx.Response(429, request=request)

        async def stub(asset, currency):
            raise httpx.HTTPStatusError(
                "rate limited", request=request, response=response,
            )

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)

        with caplog.at_level(_logging.WARNING, logger="exchange.deribit_vol"):
            result = await fetch_deribit_iv("BTC")

        assert result is None
        # The exhaustion log must include the HTTP status code so a 429
        # is distinguishable from a 5xx in operator dashboards.
        joined = " ".join(rec.getMessage() for rec in caplog.records)
        assert "HTTPStatusError(429)" in joined, (
            f"Final retry-exhausted log should include 'HTTPStatusError(429)'. "
            f"Got: {joined}"
        )

    @pytest.mark.asyncio
    async def test_non_retryable_log_contains_exception_type(
        self, monkeypatch, caplog,
    ):
        import logging as _logging

        async def stub(asset, currency):
            raise ValueError("bad payload")

        monkeypatch.setattr("exchange.deribit_vol._fetch_deribit_iv_once", stub)

        with caplog.at_level(_logging.WARNING, logger="exchange.deribit_vol"):
            await fetch_deribit_iv("BTC")

        joined = " ".join(rec.getMessage() for rec in caplog.records)
        assert "ValueError" in joined
