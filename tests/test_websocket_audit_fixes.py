"""Audit-fix tests for exchange/websocket.py:

  Item 1 — Graceful close now triggers the same backoff as exception
            close. Previously a server-side restart that closed
            connections cleanly busy-looped reconnects with zero delay.

  Item 2 — subscribe() sends immediately when the connection is open.
            Previously it only added to a set; new channels weren't
            sent until the next reconnect.

  Item 3 — Reconnect backoff includes random jitter [0.5×, 1.5×) to
            avoid thundering-herd on shared outages / K8s rollouts.

  Item 4 — Reconnect counter only resets after the connection has held
            for _STABLE_CONNECTION_SECONDS. A flapping connection no
            longer defeats the exponential backoff.

websocket.py had zero test coverage before this audit. Behavior tests
mock _connect_and_listen / _send_subscribe / asyncio.sleep — there's no
real Pacifica connection; we're testing the lifecycle wiring around
the WS adapter.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest

from exchange.websocket import PacificaWebSocket


# ── Item 1: backoff on graceful close ──


class TestGracefulCloseBackoff:
    """If _connect_and_listen returns without raising (graceful close),
    connect() must still apply backoff before the next iteration. The
    previous code only backed off on exception, so a server gracefully
    closing connections caused immediate-retry busy-loop."""

    @pytest.mark.asyncio
    async def test_graceful_close_triggers_sleep(self, monkeypatch):
        """Mock _connect_and_listen to return normally (graceful close)
        twice, then stop. Verify asyncio.sleep was called between
        iterations."""
        ws = PacificaWebSocket()
        call_count = {"connect": 0}
        sleep_delays: list[float] = []

        async def fake_connect_and_listen(self):
            call_count["connect"] += 1
            if call_count["connect"] >= 3:
                self._running = False
            # Return normally — simulates graceful close.

        async def fake_sleep(delay):
            sleep_delays.append(delay)

        monkeypatch.setattr(
            PacificaWebSocket, "_connect_and_listen", fake_connect_and_listen,
        )
        monkeypatch.setattr("exchange.websocket.asyncio.sleep", fake_sleep)

        await ws.connect()

        # 3 connection attempts, 2 sleeps in between.
        assert call_count["connect"] == 3
        assert len(sleep_delays) == 2
        # Each sleep was a positive delay (no busy-loop).
        assert all(d > 0 for d in sleep_delays), (
            f"Graceful close must back off — got delays {sleep_delays}"
        )

    @pytest.mark.asyncio
    async def test_exception_close_also_triggers_sleep(self, monkeypatch):
        """The exception path was already correct; this is a regression
        guard so a future refactor doesn't accidentally drop it."""
        ws = PacificaWebSocket()
        call_count = {"connect": 0}
        sleep_delays: list[float] = []

        async def fake_connect_and_listen(self):
            call_count["connect"] += 1
            if call_count["connect"] >= 3:
                self._running = False
                raise ConnectionError("third call gives up")
            raise ConnectionError("transient")

        async def fake_sleep(delay):
            sleep_delays.append(delay)

        monkeypatch.setattr(
            PacificaWebSocket, "_connect_and_listen", fake_connect_and_listen,
        )
        monkeypatch.setattr("exchange.websocket.asyncio.sleep", fake_sleep)

        await ws.connect()

        # Same 3 connects + 2 sleeps shape as the graceful path.
        assert call_count["connect"] == 3
        assert len(sleep_delays) == 2


# ── Item 2: subscribe sends immediately when connected ──


class TestSubscribeImmediate:
    """subscribe() must dispatch the message NOW if a connection is
    open, not just queue for next reconnect."""

    @pytest.mark.asyncio
    async def test_subscribe_dispatches_when_open(self, monkeypatch):
        ws = PacificaWebSocket()
        sends: list[str] = []

        async def record_send(channel):
            sends.append(channel)

        ws._send_subscribe = record_send

        # Fake an open connection.
        class _FakeState:
            name = "OPEN"

        class _FakeWs:
            state = _FakeState()

        ws._ws = _FakeWs()

        ws.subscribe("orderbook.BTC", "trades.ETH")
        # Yield twice so create_task'd coroutines run to completion.
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert sorted(sends) == ["orderbook.BTC", "trades.ETH"]
        # Channels are also persisted for next reconnect.
        assert "orderbook.BTC" in ws._subscriptions
        assert "trades.ETH" in ws._subscriptions

    @pytest.mark.asyncio
    async def test_subscribe_does_not_send_when_ws_is_none(self):
        """No connection yet — subscribe() must not crash and just
        queues the channel for next connect."""
        ws = PacificaWebSocket()
        sends: list[str] = []

        async def record_send(channel):
            sends.append(channel)

        ws._send_subscribe = record_send

        ws.subscribe("orderbook.BTC")
        await asyncio.sleep(0)

        assert sends == []
        assert "orderbook.BTC" in ws._subscriptions

    @pytest.mark.asyncio
    async def test_subscribe_does_not_send_when_ws_is_not_open(self):
        """_ws exists but state isn't OPEN (e.g. CLOSING). Don't try
        to send; just queue."""
        ws = PacificaWebSocket()
        sends: list[str] = []

        async def record_send(channel):
            sends.append(channel)

        ws._send_subscribe = record_send

        class _ClosingState:
            name = "CLOSING"

        class _FakeWs:
            state = _ClosingState()

        ws._ws = _FakeWs()
        ws.subscribe("orderbook.BTC")
        await asyncio.sleep(0)

        assert sends == []
        assert "orderbook.BTC" in ws._subscriptions

    @pytest.mark.asyncio
    async def test_subscribe_idempotent_does_not_resend_known_channels(
        self, monkeypatch,
    ):
        """If a channel is already in the subscription set, subscribe()
        with the same channel must NOT re-dispatch — protects against
        double-subscribe storms in callback re-registration patterns."""
        ws = PacificaWebSocket()
        sends: list[str] = []

        async def record_send(channel):
            sends.append(channel)

        ws._send_subscribe = record_send

        class _FakeState:
            name = "OPEN"

        class _FakeWs:
            state = _FakeState()

        ws._ws = _FakeWs()

        ws.subscribe("orderbook.BTC")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert sends == ["orderbook.BTC"]

        # Second subscribe with same channel — must not re-dispatch.
        ws.subscribe("orderbook.BTC")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert sends == ["orderbook.BTC"], (
            "Already-subscribed channel must not re-dispatch"
        )


# ── Item 3: backoff jitter ──


class TestBackoffJitter:
    """Source check: connect()'s backoff calculation must apply
    randomness so concurrent reconnects don't synchronize."""

    def test_connect_uses_random_in_backoff(self):
        src = inspect.getsource(PacificaWebSocket.connect)
        assert "random.random()" in src, (
            "connect() must apply jitter via random.random() "
            "to avoid thundering-herd on shared outages."
        )


# ── Item 4: stable-connection counter reset ──


class TestStableConnectionResetSemantics:
    """The reconnect-attempt counter must only zero after the connection
    has been live for _STABLE_CONNECTION_SECONDS. Resetting on every
    successful connect (the previous behavior) defeated backoff for
    flapping connections."""

    def test_stable_connection_constant_exists(self):
        assert hasattr(PacificaWebSocket, "_STABLE_CONNECTION_SECONDS")
        assert PacificaWebSocket._STABLE_CONNECTION_SECONDS > 0

    def test_reset_after_stable_method_exists(self):
        assert hasattr(PacificaWebSocket, "_reset_after_stable")
        assert inspect.iscoroutinefunction(
            PacificaWebSocket._reset_after_stable
        )

    def test_connect_and_listen_no_longer_resets_counter_synchronously(self):
        """The previous `self._reconnect_count = 0` line at connect time
        is gone — the reset is now deferred to _reset_after_stable."""
        src = inspect.getsource(PacificaWebSocket._connect_and_listen)
        # The synchronous reset on connect must be gone.
        assert "self._reconnect_count = 0" not in src, (
            "Reset moved to _reset_after_stable so flapping doesn't "
            "defeat backoff (audit fix item 4)."
        )
        # The deferred reset task must be created.
        assert "_reset_after_stable" in src

    def test_reset_after_stable_zeros_counter(self):
        """The function body must actually zero the counter (after
        the stability sleep). Source inspection guards against a
        future refactor that drops the assignment."""
        src = inspect.getsource(PacificaWebSocket._reset_after_stable)
        assert "self._reconnect_count = 0" in src
        assert "_STABLE_CONNECTION_SECONDS" in src

class TestLifecycleCallbacks:
    """#7 — connection state callbacks. Lets dependent components react
    to feed-up / feed-down without polling. Symmetry guarantee: every
    fired on_connect is paired with exactly one on_disconnect."""

    def test_on_connect_and_on_disconnect_methods_exist(self):
        ws = PacificaWebSocket()
        assert callable(getattr(ws, "on_connect", None))
        assert callable(getattr(ws, "on_disconnect", None))

    @pytest.mark.asyncio
    async def test_fire_lifecycle_invokes_async_callback(self):
        ws = PacificaWebSocket()
        called = []

        async def cb():
            called.append("async-fired")

        ws.on_connect(cb)
        await ws._fire_lifecycle("connect")
        assert called == ["async-fired"]

    @pytest.mark.asyncio
    async def test_fire_lifecycle_invokes_sync_callback(self):
        """Sync callables are supported for ergonomics (state flips
        don't need to be async)."""
        ws = PacificaWebSocket()
        called = []

        def sync_cb():
            called.append("sync-fired")

        ws.on_disconnect(sync_cb)
        await ws._fire_lifecycle("disconnect")
        assert called == ["sync-fired"]

    @pytest.mark.asyncio
    async def test_multiple_callbacks_all_fire_in_order(self):
        ws = PacificaWebSocket()
        order = []

        async def first():
            order.append("first")

        def second():
            order.append("second")

        async def third():
            order.append("third")

        ws.on_connect(first)
        ws.on_connect(second)
        ws.on_connect(third)
        await ws._fire_lifecycle("connect")
        assert order == ["first", "second", "third"]

    @pytest.mark.asyncio
    async def test_callback_error_does_not_block_others(self):
        """A buggy callback logs and continues — must not prevent
        subsequent callbacks from running, otherwise one bad consumer
        could break the whole feed-down notification chain."""
        ws = PacificaWebSocket()
        called_after_error = []

        async def boom():
            raise RuntimeError("bad consumer")

        async def good():
            called_after_error.append("ran")

        ws.on_disconnect(boom)
        ws.on_disconnect(good)
        # Should NOT raise.
        await ws._fire_lifecycle("disconnect")
        assert called_after_error == ["ran"]

    @pytest.mark.asyncio
    async def test_symmetric_pairing_on_successful_connect(
        self, monkeypatch,
    ):
        """When _connect_and_listen succeeds (gets to a live connection),
        on_connect fires once AND on_disconnect fires once on exit. No
        orphan events.

        Test fake forces both listener and heartbeat to terminate fast:
          - listener exits via StopAsyncIteration (empty message stream)
          - heartbeat exits via the except-break path (ping raises)
        With heartbeat_interval=0.01 the cycle completes in ~10ms.
        """
        ws = PacificaWebSocket(heartbeat_interval=0.01)
        events: list[str] = []

        ws.on_connect(lambda: events.append("connect"))
        ws.on_disconnect(lambda: events.append("disconnect"))

        class _FakeWs:
            class state:
                name = "OPEN"

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

            async def ping(self):
                # Force the heartbeat loop's except-break path so the
                # task ends quickly instead of looping for 15s.
                raise ConnectionError("simulated close")

            async def send(self, msg):
                return None

        class _FakeConnectCm:
            async def __aenter__(self):
                return _FakeWs()

            async def __aexit__(self, *args):
                return None

        def fake_connect(url, **kwargs):
            return _FakeConnectCm()

        monkeypatch.setattr("exchange.websocket.websockets.connect", fake_connect)

        # Run one full _connect_and_listen cycle.
        await ws._connect_and_listen()

        assert events == ["connect", "disconnect"]

    @pytest.mark.asyncio
    async def test_no_orphan_disconnect_when_connect_raises(
        self, monkeypatch,
    ):
        """If websockets.connect() raises before we ever had a live
        connection, NO callbacks fire. Otherwise consumers would see
        a disconnect event without a paired connect."""
        ws = PacificaWebSocket()
        events: list[str] = []

        ws.on_connect(lambda: events.append("connect"))
        ws.on_disconnect(lambda: events.append("disconnect"))

        class _BoomCm:
            async def __aenter__(self):
                raise ConnectionError("network blip")

            async def __aexit__(self, *args):
                return None

        monkeypatch.setattr(
            "exchange.websocket.websockets.connect",
            lambda *a, **kw: _BoomCm(),
        )

        with pytest.raises(ConnectionError):
            await ws._connect_and_listen()

        # No callbacks fired — neither connect nor disconnect.
        assert events == []


class TestSubscribeDispatch:
    """#6 (revised after reading Pacifica docs): private channels need
    a `params.account` field, public symbol channels need `params.symbol`,
    and `prices` needs neither. The previous _send_subscribe only
    handled symbol-keyed subscriptions — private subs were silently
    malformed."""

    @pytest.mark.asyncio
    async def test_symbol_channel_uses_symbol_field(self):
        ws = PacificaWebSocket()
        sent: list[dict] = []

        class _FakeWs:
            class state:
                name = "OPEN"

            async def send(self, msg):
                import json as _json
                sent.append(_json.loads(msg))

        ws._ws = _FakeWs()
        await ws._send_subscribe("orderbook.BTC")
        assert sent == [{
            "method": "subscribe",
            "params": {"source": "orderbook", "symbol": "BTC"},
        }]

    @pytest.mark.asyncio
    async def test_account_channel_uses_account_field(self):
        ws = PacificaWebSocket(account="42trU9A5pubkey")
        sent: list[dict] = []

        class _FakeWs:
            class state:
                name = "OPEN"

            async def send(self, msg):
                import json as _json
                sent.append(_json.loads(msg))

        ws._ws = _FakeWs()
        await ws._send_subscribe("account_positions")
        assert sent == [{
            "method": "subscribe",
            "params": {"source": "account_positions", "account": "42trU9A5pubkey"},
        }]

    @pytest.mark.asyncio
    async def test_account_subscribe_skipped_when_account_missing(
        self, caplog,
    ):
        """If the client wasn't constructed with `account=...`, an
        account_* subscription is skipped with a warning — better than
        silently sending a malformed subscribe Pacifica would reject."""
        import logging as _logging

        ws = PacificaWebSocket()  # no account
        sent: list[dict] = []

        class _FakeWs:
            class state:
                name = "OPEN"

            async def send(self, msg):
                import json as _json
                sent.append(_json.loads(msg))

        ws._ws = _FakeWs()

        with caplog.at_level(_logging.WARNING, logger="exchange.websocket"):
            await ws._send_subscribe("account_positions")

        assert sent == [], "Must NOT send a malformed subscribe"
        joined = " ".join(rec.getMessage() for rec in caplog.records)
        assert "account_positions" in joined
        assert "account=" in joined or "wallet pubkey" in joined.lower()

    @pytest.mark.asyncio
    async def test_prices_channel_has_no_extra_field(self):
        """`prices` is account-less and symbol-less — just the source name."""
        ws = PacificaWebSocket()
        sent: list[dict] = []

        class _FakeWs:
            class state:
                name = "OPEN"

            async def send(self, msg):
                import json as _json
                sent.append(_json.loads(msg))

        ws._ws = _FakeWs()
        await ws._send_subscribe("prices")
        assert sent == [{"method": "subscribe", "params": {"source": "prices"}}]

    @pytest.mark.asyncio
    async def test_account_param_does_not_leak_into_symbol_channels(self):
        """Even when the client carries an account, public symbol
        subscriptions must NOT include the account field — Pacifica
        would reject the extra parameter."""
        ws = PacificaWebSocket(account="42trU9A5pubkey")
        sent: list[dict] = []

        class _FakeWs:
            class state:
                name = "OPEN"

            async def send(self, msg):
                import json as _json
                sent.append(_json.loads(msg))

        ws._ws = _FakeWs()
        await ws._send_subscribe("trades.BTC")
        params = sent[0]["params"]
        assert params == {"source": "trades", "symbol": "BTC"}
        assert "account" not in params


class TestStableConnectionCancellation:
    """Separate sub-class for the cancellation test. Lives here because
    sequencing the lifecycle tests inserted a class header in the
    middle of the original TestStableConnectionResetSemantics block."""

    @pytest.mark.asyncio
    async def test_reset_after_stable_handles_cancellation(self):
        """If the connection ends before the stability threshold, the
        task is cancelled — we must NOT zero the counter in that case."""
        ws = PacificaWebSocket()
        ws._reconnect_count = 5

        # Patch sleep to raise CancelledError mid-wait.
        async def cancelled_sleep(delay):
            raise asyncio.CancelledError()

        # Run the helper directly with patched sleep.
        import exchange.websocket as ws_mod
        orig_sleep = ws_mod.asyncio.sleep
        ws_mod.asyncio.sleep = cancelled_sleep
        try:
            # Should swallow CancelledError silently.
            await ws._reset_after_stable()
        finally:
            ws_mod.asyncio.sleep = orig_sleep

        # Counter NOT reset — connection didn't reach stability.
        assert ws._reconnect_count == 5
