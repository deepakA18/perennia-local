"""Runtime hardening tests for local/offline production edges.

These tests are intentionally DB-free and exercise runtime-critical validation
and parsing behavior that must remain stable for FE↔BE integration.
"""

from api.main import _pick_price
from engine.options_book import TradeError
from engine.order_engine import OrderInput


def test_pick_price_accepts_scalar_dict_and_list_shapes() -> None:
    assert _pick_price(101.25) == 101.25
    assert _pick_price({"price": "100.5"}) == 100.5
    assert _pick_price({"mark_price": 99.0}) == 99.0
    assert _pick_price([{ "mid": "88.2" }]) == 88.2


def test_pick_price_rejects_non_positive_or_invalid_payloads() -> None:
    assert _pick_price(None) is None
    assert _pick_price("nan") is None
    assert _pick_price(0) is None
    assert _pick_price(-1) is None
    assert _pick_price({"unknown": 12}) is None


def _base_order_input(**overrides: object) -> OrderInput:
    data: dict[str, object] = {
        "user": "runtime_test_user",
        "asset": "BTC",
        "strike": 97_000.0,
        "option_type": "call",
        "is_long": True,
        "size": 0.1,
        "order_type": "market",
        "duration": "GTC",
        "limit_price": None,
        "stop_price": None,
    }
    data.update(overrides)
    return OrderInput(**data)


def test_order_input_requires_limit_price_for_limit_types() -> None:
    inp = _base_order_input(order_type="limit", limit_price=None)
    try:
        inp.validate()
        assert False, "Expected TradeError for missing limit price"
    except TradeError as exc:
        assert exc.code == "invalid_request"
        assert exc.status_code == 400


def test_order_input_requires_stop_price_for_stop_types() -> None:
    inp = _base_order_input(order_type="stop", stop_price=None)
    try:
        inp.validate()
        assert False, "Expected TradeError for missing stop price"
    except TradeError as exc:
        assert exc.code == "invalid_request"
        assert exc.status_code == 400


def test_order_input_rejects_non_positive_size() -> None:
    inp = _base_order_input(size=0.0)
    try:
        inp.validate()
        assert False, "Expected TradeError for non-positive size"
    except TradeError as exc:
        assert "size" in exc.detail
