"""API-level contract tests for /api/option/order."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import options as options_routes


class _DummyOrderEngine:
    async def submit_order(self, _order_input):
        now = datetime.now(timezone.utc)
        return SimpleNamespace(
            id="ord_test_1",
            user="wallet_test",
            asset="BTC",
            strike=97_000.0,
            option_type="call",
            is_long=True,
            size=0.25,
            filled_size=0.25,
            limit_price=None,
            stop_price=None,
            order_type="market",
            duration="GTC",
            status="filled",
            margin_reserved=0.0,
            expires_at=None,
            triggered_at=None,
            created_at=now,
            updated_at=now,
            last_error=None,
            rejection_reason=None,
            fills=[],
        )


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(options_routes.router, prefix="/api")
    app.state.components = SimpleNamespace(order_engine=_DummyOrderEngine())
    return TestClient(app)


def test_submit_order_contract_requires_limit_price(monkeypatch):
    async def _fake_auth(_request, requested_user):
        return requested_user

    monkeypatch.setattr(options_routes, "require_authorized_user", _fake_auth)

    with _build_client() as client:
        res = client.post(
            "/api/option/order",
            json={
                "user": "wallet_test",
                "asset": "BTC",
                "strike": 97_000,
                "option_type": "call",
                "is_long": True,
                "size": 0.25,
                "order_type": "limit",
                "duration": "GTC",
            },
        )

    assert res.status_code == 400
    body = res.json()
    assert body["code"] == "invalid_request"
    assert "limit_price" in body["message"]


def test_submit_order_contract_requires_stop_price(monkeypatch):
    async def _fake_auth(_request, requested_user):
        return requested_user

    monkeypatch.setattr(options_routes, "require_authorized_user", _fake_auth)

    with _build_client() as client:
        res = client.post(
            "/api/option/order",
            json={
                "user": "wallet_test",
                "asset": "BTC",
                "strike": 97_000,
                "option_type": "call",
                "is_long": True,
                "size": 0.25,
                "order_type": "stop",
                "duration": "GTC",
            },
        )

    assert res.status_code == 400
    body = res.json()
    assert body["code"] == "invalid_request"
    assert "stop_price" in body["message"]


def test_submit_order_returns_serialized_order(monkeypatch):
    async def _fake_auth(_request, requested_user):
        return requested_user

    monkeypatch.setattr(options_routes, "require_authorized_user", _fake_auth)

    with _build_client() as client:
        res = client.post(
            "/api/option/order",
            json={
                "user": "wallet_test",
                "asset": "BTC",
                "strike": 97_000,
                "option_type": "call",
                "is_long": True,
                "size": 0.25,
                "order_type": "market",
                "duration": "GTC",
            },
        )

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == "ord_test_1"
    assert body["user"] == "wallet_test"
    assert body["status"] == "filled"
    assert body["remaining_size"] == 0
    assert body["fills"] == []
