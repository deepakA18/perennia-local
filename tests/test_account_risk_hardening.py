"""Account-level hardening tests for auth and order payload boundaries."""

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from api.auth import is_anonymous_user, require_authorized_user
from api.routes.options import SubmitOrderBody
from engine.risk_engine import RiskConfig


def _request_without_auth() -> Request:
    return Request({"type": "http", "method": "GET", "headers": []})


def test_is_anonymous_user_prefix_rule() -> None:
    assert is_anonymous_user("anon-123abc")
    assert not is_anonymous_user("wallet_123")
    assert not is_anonymous_user(None)


@pytest.mark.asyncio
async def test_require_authorized_user_passthrough_when_auth_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PRIVY_APP_ID", raising=False)
    req = _request_without_auth()
    assert await require_authorized_user(req, "wallet_abc") == "wallet_abc"


@pytest.mark.asyncio
async def test_require_authorized_user_allows_anon_user_even_when_auth_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRIVY_APP_ID", "app_enabled")
    req = _request_without_auth()
    assert await require_authorized_user(req, "anon-safe-user") == "anon-safe-user"


def test_submit_order_body_valid_example() -> None:
    body = SubmitOrderBody(
        user="wallet_abc",
        asset="BTC",
        strike=97_000,
        option_type="call",
        is_long=True,
        size=0.25,
        order_type="limit",
        duration="GTC",
        limit_price=1200,
    )
    assert body.asset == "BTC"
    assert body.size == 0.25


def test_submit_order_body_rejects_invalid_size_bounds() -> None:
    max_position_size = RiskConfig().max_size_per_position

    with pytest.raises(ValidationError):
        SubmitOrderBody(
            user="wallet_abc",
            asset="BTC",
            strike=97_000,
            option_type="call",
            is_long=True,
            size=0,
            order_type="market",
            duration="GTC",
        )

    with pytest.raises(ValidationError):
        SubmitOrderBody(
            user="wallet_abc",
            asset="BTC",
            strike=97_000,
            option_type="call",
            is_long=True,
            size=max_position_size + 0.5,
            order_type="market",
            duration="GTC",
        )
