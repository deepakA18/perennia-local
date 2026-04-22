"""Market-feed payload parsing tests used by runtime spot updates."""

from __future__ import annotations

from api.deps import _pick_funding_from_payload, _pick_price_from_payload


def test_pick_price_from_flat_dict():
    assert _pick_price_from_payload({"mark_price": "71234.5"}) == 71234.5
    assert _pick_price_from_payload({"oracle_price": 70000}) == 70000.0


def test_pick_price_from_orderbook_levels():
    payload = {
        "bids": [[71000, 1.0]],
        "asks": [[71100, 1.0]],
    }
    assert _pick_price_from_payload(payload) == 71050.0


def test_pick_price_from_trade_list():
    assert _pick_price_from_payload([{"price": "70123.0"}]) == 70123.0


def test_pick_price_invalid_payloads():
    assert _pick_price_from_payload({}) is None
    assert _pick_price_from_payload(None) is None
    assert _pick_price_from_payload({"price": -1}) is None


def test_pick_funding_rate_variants():
    assert _pick_funding_from_payload({"funding_rate": "0.0001"}) == 0.0001
    assert _pick_funding_from_payload({"fundingRate": -0.0002}) == -0.0002
    assert _pick_funding_from_payload({}) is None
