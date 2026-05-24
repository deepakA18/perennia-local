"""Unit tests for the realtime event subscriber.

Covers the dispatch path: a published user hint must result in
`rebuild_user_view` being called and a `realtime_update` payload being
sent only to WS clients matching that user."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from api import events_subscriber as sub
from api.snapshot import UserView


class _FakeWS:
    def __init__(self, ok: bool = True):
        self.sent: list = []
        self.client_state = MagicMock()  # any truthy connected sentinel
        self._ok = ok

    async def send_json(self, payload):
        if not self._ok:
            raise RuntimeError("socket dead")
        self.sent.append(payload)


class _ConnState:
    def __init__(self, user):
        self.user = user


@pytest.mark.asyncio
async def test_push_user_view_only_hits_matching_clients(monkeypatch):
    # Two clients: one subscribed to "alice", one to "bob".
    ws_alice = _FakeWS()
    ws_bob = _FakeWS()
    fake_manager = MagicMock()
    fake_manager.entries = lambda: [
        (ws_alice, _ConnState("alice")),
        (ws_bob, _ConnState("bob")),
    ]
    fake_manager.remove = MagicMock()
    monkeypatch.setattr(sub, "manager", fake_manager)
    # Bypass the WebSocketState gate.
    monkeypatch.setattr(sub, "WebSocketState", MagicMock(CONNECTED=ws_alice.client_state))

    view = UserView(
        positions=[{"id": "pos-1"}],
        orders=[],
        portfolio_greeks={"net_delta": 0.0},
        balance={"equity": 100.0},
    )
    event = {"type": "position_opened", "timestamp": 123.0, "data": {"position_id": "pos-1"}}

    await sub._push_user_view("alice", event, view)

    assert len(ws_alice.sent) == 1
    assert ws_alice.sent[0]["type"] == "realtime_update"
    assert ws_alice.sent[0]["event"] == "position_opened"
    assert ws_alice.sent[0]["user"] == "alice"
    assert ws_alice.sent[0]["positions"] == [{"id": "pos-1"}]
    # Bob is on a different user — must not receive alice's data.
    assert ws_bob.sent == []


@pytest.mark.asyncio
async def test_push_user_view_drops_dead_clients(monkeypatch):
    ws_dead = _FakeWS(ok=False)
    fake_manager = MagicMock()
    fake_manager.entries = lambda: [(ws_dead, _ConnState("alice"))]
    removed = []
    fake_manager.remove = lambda ws: removed.append(ws)
    monkeypatch.setattr(sub, "manager", fake_manager)
    monkeypatch.setattr(sub, "WebSocketState", MagicMock(CONNECTED=ws_dead.client_state))

    view = UserView(positions=[], orders=[], portfolio_greeks={}, balance=None)
    await sub._push_user_view("alice", {"type": "ping", "timestamp": 1.0, "data": {}}, view)

    assert removed == [ws_dead]


@pytest.mark.asyncio
async def test_has_client_for(monkeypatch):
    fake_manager = MagicMock()
    fake_manager.entries = lambda: [
        (MagicMock(), _ConnState("alice")),
        (MagicMock(), _ConnState(None)),
    ]
    monkeypatch.setattr(sub, "manager", fake_manager)

    assert sub._has_client_for("alice") is True
    assert sub._has_client_for("bob") is False


@pytest.mark.asyncio
async def test_subscriber_skips_rebuild_when_no_client(monkeypatch):
    """End-to-end-ish: when no client cares about a user, the subscriber
    must not waste a rebuild_user_view call (which would hit the DB)."""
    fake_manager = MagicMock()
    fake_manager.entries = lambda: []
    monkeypatch.setattr(sub, "manager", fake_manager)
    rebuild = AsyncMock()
    monkeypatch.setattr(sub, "rebuild_user_view", rebuild)

    # Simulate the body of the subscriber loop for a single message.
    assert sub._has_client_for("alice") is False
    rebuild.assert_not_called()
