"""Pre-trade gates added in the order_engine.py audit:

  Item 1 — submit_order calls validate_new_position +
            check_capacity_for_new_position before creating the order.
  Item 2 — FOK and IOC paths defensively re-check is_halted.
  Item 3 — stop-market path runs orders through the hedge gate.

Behavior tests use the same fake-objects pattern as
tests/test_h_batch_c.py::TestMarketOrderHedgeGate. Source-inspection
tests document intent so a future refactor can't silently drop the
gates.
"""

from __future__ import annotations

import inspect

import pytest

from engine.order_engine import OrderEngine, OrderInput
from engine.options_book import TradeError


# ── Shared fakes ──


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
    mid = 97.5
    # Side-specific margins (audit fix). Long = entry premium floor,
    # short = SPAN-derived (typically larger for OTM options). The
    # back-compat margin_required alias matches margin_required_long.
    margin_required_long = 50.0
    margin_required_short = 75.0
    margin_required = 50.0
    greeks = _Greeks()


class FakeQuoteEngine:
    def quote(self, asset, strike, spot, option_type, **kwargs):
        return _Quote()


class FakeHedgeEngineAvailable:
    async def estimate_hedge_cost(self, asset, delta_amount):
        return {
            "available": True,
            "total_cost": 0.0,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }


class FakeHedgeEngineUnavailable:
    async def estimate_hedge_cost(self, asset, delta_amount):
        return {
            "available": False,
            "total_cost": 0.0,
            "slippage_cost": 0.0,
            "fee_cost": 0.0,
        }


class FakeOptionsBook:
    r = 0.0
    f = 1 / 8760

    def __init__(self) -> None:
        self.opened: list[dict] = []

    async def open_position(self, **kwargs):
        self.opened.append(kwargs)
        return {"position": {"id": "pos-1"}}


def _make_engine(*, risk_engine, hedge_engine=None, options_book=None) -> OrderEngine:
    engine = OrderEngine.__new__(OrderEngine)
    engine.quote_engine = FakeQuoteEngine()
    engine.risk_engine = risk_engine
    engine.hedge_engine = hedge_engine or FakeHedgeEngineAvailable()
    engine.options_book = options_book or FakeOptionsBook()
    engine.get_spot_prices = lambda: {"BTC": 100_000.0}
    engine.get_fresh_spot = lambda asset, ttl: 100_000.0
    engine.get_vol = lambda asset: 0.5
    engine.quote_ttl_sec = 10.0
    return engine


def _market_input(**overrides) -> OrderInput:
    base = {
        "user": "alice",
        "asset": "BTC",
        "strike": 100_000.0,
        "option_type": "call",
        "is_long": True,
        "size": 1.0,
        "order_type": "market",
        "duration": "GTC",
    }
    base.update(overrides)
    return OrderInput(**base)


# ── Item 1: validate_new_position + check_capacity_for_new_position ──


class TestSubmitOrderCallsValidateNewPosition:
    """Pre-trade gate must run before create_order. If validate rejects,
    we raise TradeError and never write the order row."""

    @pytest.mark.asyncio
    async def test_raises_400_on_generic_validation_failure(self, monkeypatch):
        class FakeRisk:
            is_halted = False
            halt_reasons = []

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                return False, "Insufficient margin: need $1000, available $50"

            async def check_capacity_for_new_position(self, **kwargs):
                return True, "ok"

        create_order_calls: list = []

        async def stub_create_order(data):
            create_order_calls.append(data)
            return None

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        engine = _make_engine(risk_engine=FakeRisk())

        with pytest.raises(TradeError) as exc_info:
            await engine.submit_order(_market_input())

        assert exc_info.value.status_code == 400
        assert create_order_calls == [], (
            "create_order must NOT run when validate rejects"
        )

    @pytest.mark.asyncio
    async def test_raises_503_when_halted(self, monkeypatch):
        class FakeRisk:
            is_halted = True

            @property
            def halt_reasons(self):
                from engine.risk_engine import HaltReason
                return [HaltReason.VOL_SPIKE]

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                return False, "trading_halted"

            async def check_capacity_for_new_position(self, **kwargs):
                return True, "ok"

        create_order_calls: list = []

        async def stub_create_order(data):
            create_order_calls.append(data)
            return None

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        engine = _make_engine(risk_engine=FakeRisk())

        with pytest.raises(TradeError) as exc_info:
            await engine.submit_order(_market_input())

        assert exc_info.value.status_code == 503
        assert create_order_calls == []


class TestSubmitOrderCallsCheckCapacity:
    """Protocol-wide capacity check (max_oi, max_portfolio_delta) must
    block order creation when breached."""

    @pytest.mark.asyncio
    async def test_oi_breach_raises_503(self, monkeypatch):
        class FakeRisk:
            is_halted = False
            halt_reasons = []

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                return True, "ok"

            async def check_capacity_for_new_position(self, **kwargs):
                return False, "oi_breach"

        create_order_calls: list = []

        async def stub_create_order(data):
            create_order_calls.append(data)
            return None

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        engine = _make_engine(risk_engine=FakeRisk())

        with pytest.raises(TradeError) as exc_info:
            await engine.submit_order(_market_input())

        assert exc_info.value.status_code == 503
        assert "oi_breach" in str(exc_info.value)
        assert create_order_calls == []

    @pytest.mark.asyncio
    async def test_delta_breach_raises_503(self, monkeypatch):
        class FakeRisk:
            is_halted = False
            halt_reasons = []

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                return True, "ok"

            async def check_capacity_for_new_position(self, **kwargs):
                return False, "delta_breach"

        async def stub_create_order(data):
            raise AssertionError("should not run")

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        engine = _make_engine(risk_engine=FakeRisk())

        with pytest.raises(TradeError) as exc_info:
            await engine.submit_order(_market_input())

        assert "delta_breach" in str(exc_info.value)


class TestValidateRunsBeforeCheckCapacity:
    """If both gates would reject, validate's reason wins (it runs first).
    Pinning the order so a future refactor that swaps them is visible."""

    @pytest.mark.asyncio
    async def test_validate_failure_wins_over_capacity_failure(self, monkeypatch):
        class FakeRisk:
            is_halted = False
            halt_reasons = []
            capacity_called = False

            async def refresh_account_state(self, user, spots):
                return []

            async def validate_new_position(self, **kwargs):
                return False, "Size 100 exceeds max 10"

            async def check_capacity_for_new_position(self, **kwargs):
                FakeRisk.capacity_called = True
                return False, "oi_breach"

        async def stub_create_order(data):
            raise AssertionError("should not run")

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        engine = _make_engine(risk_engine=FakeRisk())

        with pytest.raises(TradeError) as exc_info:
            await engine.submit_order(_market_input(size=100.0))

        assert "Size 100" in str(exc_info.value)
        assert FakeRisk.capacity_called is False, (
            "check_capacity_for_new_position should not run after validate fails"
        )


# ── Item 2: FOK / IOC defensive halt checks ──


class _PassingRisk:
    """Validate + capacity pass; halt state is the variable under test."""

    def __init__(self, *, is_halted: bool):
        self.is_halted = is_halted

    @property
    def halt_reasons(self):
        from engine.risk_engine import HaltReason
        return [HaltReason.VOL_SPIKE] if self.is_halted else []

    async def refresh_account_state(self, user, spots):
        return []

    async def validate_new_position(self, **kwargs):
        # Validate doesn't see halt — emulating the race window where
        # halt arms between validate and the FOK/IOC settlement.
        return True, "ok"

    async def check_capacity_for_new_position(self, **kwargs):
        return True, "ok"


class TestFokHaltCheck:
    """FOK path must reject if halt arms after validate."""

    @pytest.mark.asyncio
    async def test_halted_fok_rejects_via_reject_order(self, monkeypatch):
        rejections: list[dict] = []

        async def stub_create_order(data):
            class _O:
                id = "order-fok"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_update_order(order_id, updates):
            if updates.get("status") == "rejected":
                rejections.append(updates)

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        monkeypatch.setattr("engine.state.update_order", stub_update_order)

        engine = _make_engine(risk_engine=_PassingRisk(is_halted=True))
        await engine.submit_order(_market_input(
            order_type="limit", duration="FOK", limit_price=200.0,
        ))

        assert len(rejections) == 1
        assert "halted" in (rejections[0].get("rejection_reason") or "").lower()


class TestIocHaltCheck:
    @pytest.mark.asyncio
    async def test_halted_ioc_rejects_via_reject_order(self, monkeypatch):
        rejections: list[dict] = []

        async def stub_create_order(data):
            class _O:
                id = "order-ioc"
                user = data["user"]
                asset = data["asset"]
                strike = data["strike"]
                option_type = data["option_type"]
                is_long = data["is_long"]
                size = data["size"]
                margin_reserved = data["margin_reserved"]
                filled_size = 0.0
            return _O()

        async def stub_update_order(order_id, updates):
            if updates.get("status") == "rejected":
                rejections.append(updates)

        monkeypatch.setattr("engine.state.create_order", stub_create_order)
        monkeypatch.setattr("engine.state.update_order", stub_update_order)

        engine = _make_engine(risk_engine=_PassingRisk(is_halted=True))
        await engine.submit_order(_market_input(
            order_type="limit", duration="IOC", limit_price=200.0,
        ))

        assert len(rejections) == 1
        assert "halted" in (rejections[0].get("rejection_reason") or "").lower()


# ── Item 3: stop-market hedge gate ──


class TestStopMarketHedgeGate:
    """Stop-market triggers must run through the hedge availability check
    so a stop cascade during a vol spike doesn't fill hedge-less."""

    @pytest.mark.asyncio
    async def test_stop_market_rejects_when_hedge_unavailable(self, monkeypatch):
        rejections: list[dict] = []
        opens: list[dict] = []

        # A triggered stop-market ready for evaluate_stop_orders.
        class _StopOrder:
            id = "stop-1"
            user = "alice"
            asset = "BTC"
            strike = 100_000.0
            option_type = "call"
            is_long = True
            size = 1.0
            stop_price = 95.0  # mid is 97.5, so triggered
            limit_price = None
            order_type = "stop"
            duration = "GTC"
            triggered_at = None
            status = "created"
            filled_size = 0.0
            margin_reserved = 50.0

        async def stub_get_open_orders():
            return [_StopOrder]

        async def stub_update_order(order_id, updates):
            if updates.get("status") == "rejected":
                rejections.append(updates)

        monkeypatch.setattr("engine.state.get_open_orders", stub_get_open_orders)
        monkeypatch.setattr("engine.state.update_order", stub_update_order)

        ob = FakeOptionsBook()

        async def fail_open(**kwargs):
            opens.append(kwargs)
            raise AssertionError("open_position must not run when hedge unavailable")

        ob.open_position = fail_open

        engine = _make_engine(
            risk_engine=_PassingRisk(is_halted=False),
            hedge_engine=FakeHedgeEngineUnavailable(),
            options_book=ob,
        )

        await engine.evaluate_stop_orders()

        assert opens == [], "open_position must not be called"
        assert len(rejections) == 1
        assert "hedge" in (rejections[0].get("rejection_reason") or "").lower()


# ── Source contracts ──


class TestSourceContracts:
    """If a future refactor accidentally drops one of the new gates, CI
    fails immediately rather than silently disabling pre-trade checks."""

    def test_submit_order_calls_validate_new_position(self):
        src = inspect.getsource(OrderEngine.submit_order)
        assert "validate_new_position" in src

    def test_submit_order_calls_check_capacity(self):
        src = inspect.getsource(OrderEngine.submit_order)
        assert "check_capacity_for_new_position" in src

    def test_validate_runs_before_create_order(self):
        """Pin the ordering: validate must precede create_order in source."""
        src = inspect.getsource(OrderEngine.submit_order)
        validate_idx = src.find("validate_new_position")
        create_idx = src.find("state.create_order(")
        assert validate_idx > 0 and create_idx > 0
        assert validate_idx < create_idx

    def test_fok_path_has_halt_check(self):
        src = inspect.getsource(OrderEngine.submit_order)
        # FOK section starts at `if input.duration == "FOK":` and has its
        # own halt-check before settle.
        fok_start = src.find('if input.duration == "FOK"')
        ioc_start = src.find('if input.duration == "IOC"')
        assert fok_start > 0 and ioc_start > 0 and ioc_start > fok_start
        fok_block = src[fok_start:ioc_start]
        assert "is_halted" in fok_block, "FOK path must check is_halted"

    def test_ioc_path_has_halt_check(self):
        src = inspect.getsource(OrderEngine.submit_order)
        ioc_start = src.find('if input.duration == "IOC"')
        # IOC section runs until the GTC/Day section.
        gtc_start = src.find("# GTC/Day limit", ioc_start)
        assert ioc_start > 0 and gtc_start > 0
        ioc_block = src[ioc_start:gtc_start]
        assert "is_halted" in ioc_block, "IOC path must check is_halted"

    def test_stop_market_path_uses_effective_price(self):
        src = inspect.getsource(OrderEngine.evaluate_stop_orders)
        # Stop market block: `if order.order_type == "stop":` ... `continue`
        stop_start = src.find('if order.order_type == "stop":')
        # Stop-limit section starts with this comment
        stop_limit_start = src.find("# Stop-limit:", stop_start)
        assert stop_start > 0 and stop_limit_start > 0
        stop_block = src[stop_start:stop_limit_start]
        assert "_get_effective_price" in stop_block, (
            "Stop-market path must run through the hedge gate via "
            "_get_effective_price (audit fix)."
        )
        assert 'hedge_estimate' in stop_block, (
            "Stop-market path must check hedge_estimate availability."
        )
