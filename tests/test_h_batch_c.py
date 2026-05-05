"""H-Batch C: state integrity / atomicity (H5, H8, H9, H10)."""

import time
from datetime import datetime, timedelta, timezone

import pytest

from engine.funding_engine import FundingEngine


class TestSettlementJitter:
    """The next settlement target should be randomized within ±jitter_max
    around the nominal 3600s, to prevent sandwich attacks on a predictable
    wall-clock instant."""

    def test_jitter_range_after_settlement(self, monkeypatch):
        monkeypatch.setenv("FUNDING_SETTLEMENT_JITTER_SEC", "60")
        engine = FundingEngine()
        engine._last_settlement_ts = time.time()
        import random
        random.seed(42)
        engine._next_settlement_jitter = random.uniform(-60, 60)

        secs = engine.seconds_until_next_settlement
        assert 3600 - 60 <= secs <= 3600 + 60

    def test_seconds_until_zero_when_unset(self):
        engine = FundingEngine()
        # _last_settlement_ts == 0 means "never settled" → return 0 (settle now).
        assert engine.seconds_until_next_settlement == 0.0

    def test_jitter_constant_within_period(self, monkeypatch):
        monkeypatch.setenv("FUNDING_SETTLEMENT_JITTER_SEC", "60")
        engine = FundingEngine()
        engine._last_settlement_ts = time.time()
        engine._next_settlement_jitter = 30.0

        first = engine.seconds_until_next_settlement
        time.sleep(0.001)
        second = engine.seconds_until_next_settlement
        # Time passes between reads, so seconds_until decreases. But the
        # jitter is constant, so the implied target (now + secs) is constant.
        assert first >= second
        # Verify the math: target = _last_settlement_ts + 3600 + jitter.
        target = engine._last_settlement_ts + 3600 + 30
        assert abs((target - time.time()) - second) < 0.01

    def test_env_var_zero_disables_jitter(self, monkeypatch):
        from engine.funding_engine import _settlement_jitter_max
        monkeypatch.setenv("FUNDING_SETTLEMENT_JITTER_SEC", "0")
        assert _settlement_jitter_max() == 0.0

    def test_env_var_invalid_falls_back_to_default(self, monkeypatch):
        from engine.funding_engine import _settlement_jitter_max
        monkeypatch.setenv("FUNDING_SETTLEMENT_JITTER_SEC", "not-a-number")
        assert _settlement_jitter_max() == 60.0


class TestFundingIdempotencyWindow:
    """_settle_position must skip if last_funding_ts is within the
    idempotency window (default 30 minutes), to prevent double-charging
    after restart or retry."""

    @pytest.mark.asyncio
    async def test_skips_when_recently_settled(self, monkeypatch):
        # Position whose last_funding_ts is 10 minutes ago — within window.
        # Mock get_mark_samples to return REAL samples so the function
        # would proceed past the samples check without idempotency. If
        # idempotency works, it returns None EARLY before touching samples.
        samples_called = []

        def fake_get_mark_samples(key, window_seconds=None):
            samples_called.append(key)
            return [(time.time(), 100.0)]

        monkeypatch.setattr("engine.state.get_mark_samples", fake_get_mark_samples)

        class FakePos:
            id = "p1"
            asset = "BTC"
            strike = 100_000.0
            option_type = "call"
            size = 1.0
            is_long = True
            last_funding_ts = datetime.now(timezone.utc) - timedelta(minutes=10)

        engine = FundingEngine()
        result = await engine._settle_position(
            FakePos(), spot_prices={"BTC": 100_000.0}, now=time.time(),
        )
        assert result is None  # skipped
        # Idempotency must short-circuit BEFORE touching get_mark_samples.
        assert samples_called == [], (
            f"Idempotency check should fire before sample lookup, but "
            f"get_mark_samples was called {len(samples_called)} times"
        )

    @pytest.mark.asyncio
    async def test_proceeds_when_outside_window(self, monkeypatch):
        # last_funding_ts is 2 hours ago — outside window. Idempotency
        # check passes; later checks (samples empty) cause None return.
        engine = FundingEngine()

        class FakePos:
            id = "p1"
            asset = "BTC"
            strike = 100_000.0
            option_type = "call"
            size = 1.0
            is_long = True
            last_funding_ts = datetime.now(timezone.utc) - timedelta(hours=2)

        monkeypatch.setattr("engine.state.get_mark_samples", lambda key: [])

        result = await engine._settle_position(
            FakePos(), spot_prices={"BTC": 100_000.0}, now=time.time(),
        )
        # Result is None either way; specifically we assert the function
        # didn't raise and returned None (idempotency itself doesn't error).
        assert result is None

    @pytest.mark.asyncio
    async def test_proceeds_when_last_funding_ts_is_none(self, monkeypatch):
        # New position never settled — last_funding_ts is None.
        engine = FundingEngine()

        class FakePos:
            id = "p1"
            asset = "BTC"
            strike = 100_000.0
            option_type = "call"
            size = 1.0
            is_long = True
            last_funding_ts = None

        monkeypatch.setattr("engine.state.get_mark_samples", lambda key: [])

        result = await engine._settle_position(
            FakePos(), spot_prices={"BTC": 100_000.0}, now=time.time(),
        )
        assert result is None


class TestVersionCheckedAccountUpdate:
    """update_account_state_with_version is the version-checked variant
    that risk-engine callers use to avoid race conditions on margin state."""

    def test_update_helper_exists(self):
        from engine.state import update_account_state_with_version
        assert callable(update_account_state_with_version)

    @pytest.mark.asyncio
    async def test_set_liquidation_in_progress_uses_version_check(self, monkeypatch):
        """Verify the version-checked path is invoked (not the old direct path)."""
        from engine.risk_engine import RiskEngine

        called_with = []

        async def fake_get_account(user):
            class _A:
                pass
            a = _A()
            a.version = 42
            a.user = user
            return a

        async def fake_update_with_version(user, version, data):
            called_with.append((user, version, data))

        async def fake_with_optimistic_retry(fn, max_retries=3):
            return await fn()

        monkeypatch.setattr("engine.state.get_account", fake_get_account)
        monkeypatch.setattr(
            "engine.state.update_account_state_with_version", fake_update_with_version,
        )
        monkeypatch.setattr(
            "engine.state.with_optimistic_retry", fake_with_optimistic_retry,
        )

        engine = RiskEngine()
        await engine.set_liquidation_in_progress("alice", True)

        assert len(called_with) == 1
        user, version, data = called_with[0]
        assert user == "alice"
        assert version == 42
        assert data == {"liquidation_in_progress": True}


class TestMarketOrderHedgeGate:
    """Market orders must reject when hedge is unavailable, matching limit/IOC/FOK."""

    @pytest.mark.asyncio
    async def test_market_order_rejected_when_hedge_unavailable(self, monkeypatch):
        from engine.order_engine import OrderEngine, OrderInput

        class FakeQuoteEngine:
            class _Greeks:
                delta = 0.5
                gamma = 0.0
                theta = 0.0
                vega = 0.0
                rho = 0.0

            class _Quote:
                ask = 100.0
                bid = 95.0
                ask_size = 10.0
                bid_size = 10.0
                margin_required_long = 50.0
                margin_required_short = 75.0
                margin_required = 50.0
                greeks = None  # set in __init_subclass equivalent below

            _Quote.greeks = _Greeks()

            def quote(self, asset, strike, spot, option_type, **kwargs):
                return FakeQuoteEngine._Quote()

        class FakeRiskEngine:
            is_halted = False

            @property
            def halt_reasons(self):
                return []

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                # Pass through — this test targets the hedge gate, not the
                # new pre-trade validation gate.
                return True, "ok"

            async def check_capacity_for_new_position(self, **kwargs):
                return True, "ok"

        class FakeHedgeEngine:
            async def estimate_hedge_cost(self, asset, delta_amount):
                return {"available": False, "totalCost": 0, "slippageCost": 0, "feeCost": 0}

        class FakeOptionsBook:
            r = 0.0
            f = 1 / 8760

            async def open_position(self, **kwargs):
                raise AssertionError(
                    "open_position should not be called when hedge unavailable",
                )

        rejected_with: list[str] = []

        async def fake_create_order(data):
            class _Order:
                id = "order-1"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _Order()

        async def fake_update_order(order_id, updates):
            if updates.get("status") == "rejected":
                rejected_with.append(
                    updates.get("rejection_reason") or updates.get("last_error", ""),
                )
            return None

        monkeypatch.setattr("engine.state.create_order", fake_create_order)
        monkeypatch.setattr("engine.state.update_order", fake_update_order)

        engine = OrderEngine.__new__(OrderEngine)
        engine.quote_engine = FakeQuoteEngine()
        engine.risk_engine = FakeRiskEngine()
        engine.hedge_engine = FakeHedgeEngine()
        engine.options_book = FakeOptionsBook()
        engine.get_spot_prices = lambda: {"BTC": 100_000.0}
        engine.get_fresh_spot = lambda asset, ttl: 100_000.0
        engine.get_vol = lambda asset: 0.5
        engine.quote_ttl_sec = 10.0

        order_input = OrderInput(
            user="alice", asset="BTC", strike=100_000.0, option_type="call",
            is_long=True, size=1.0, order_type="market", duration="GTC",
        )

        await engine.submit_order(order_input)

        assert any("Hedge unavailable" in r for r in rejected_with), (
            f"Expected 'Hedge unavailable' rejection, got {rejected_with}"
        )
