"""
Pacifica WebSocket client.

Connects to wss://test-ws.pacifica.fi/ws (testnet) or wss://ws.pacifica.fi/ws (mainnet).
Auto-reconnect with exponential backoff. Heartbeat handling.

Subscription dispatch:

  Public symbol channels — `params.symbol` carries the asset:
    orderbook.{symbol}        → L2 depth
    trades.{symbol}           → trade feed
    bbo.{symbol}              → best bid/offer
    candle.{symbol}.{tf}      → OHLCV
    mark_price_candle.{symbol}.{tf}

  Public account-less channels — just `params.source`:
    prices                    → all symbols, ~3s cadence

  Private account channels — `params.account` carries the wallet pubkey:
    account_positions         → position state
    account_orders            → resting orders
    account_order_updates     → order lifecycle events
    account_trades            → fill confirmations
    account_margin            → margin state
    account_leverage          → leverage settings
    account_info              → account metadata
    account_transfers         → deposits/withdrawals

  Pacifica's auth model: there's NO connection-level auth handshake.
  Private subscriptions are keyed by the `account` field (the wallet
  address whose state to stream). The exchange just streams data for
  whichever account is named — anyone can subscribe to any wallet's
  on-chain-derivable state. The signature requirement is only on
  trading operations (create_market_order etc.), not subscriptions.

  So `account_*` subscriptions need a wallet pubkey at construction
  time. Pass it via `account="..."`. The `api_key` param exists for
  back-compat but is not currently checked by Pacifica per their docs.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import random
from typing import Any, Awaitable, Callable, Union

import websockets
from websockets.asyncio.client import ClientConnection

from exchange.constants import (
    MAINNET_WS_URL,
    TESTNET_WS_URL,
)

logger = logging.getLogger(__name__)

# Legacy aliases for backwards compat
TESTNET_WS = TESTNET_WS_URL
MAINNET_WS = MAINNET_WS_URL

# Channel callback: async fn(channel: str, data: dict).
Callback = Callable[[str, dict[str, Any]], Awaitable[None]]

# Lifecycle callback: zero-arg sync OR async fn invoked on connect /
# disconnect. Sync callables are supported for ergonomics — short
# state-flip handlers don't need to be coroutines.
LifecycleCallback = Union[Callable[[], None], Callable[[], Awaitable[None]]]


class PacificaWebSocket:
    """
    Async WebSocket client with auto-reconnect and channel dispatch.

    Usage:
        ws = PacificaWebSocket(url=TESTNET_WS)
        ws.on("orderbook.BTC", handle_orderbook)
        ws.on("trades.BTC", handle_trades)
        await ws.connect()  # blocks, auto-reconnects
    """

    # A connection that's been live this long is considered stable; on
    # disconnect after this point we reset the reconnect-attempt counter.
    # Without this, a flapping connection (connect → drop immediately →
    # connect → drop → ...) keeps zeroing the counter and never escalates
    # the backoff. 30s is conservative — long enough to filter noise,
    # short enough that one good cycle resets after a real outage.
    _STABLE_CONNECTION_SECONDS: float = 30.0

    def __init__(
        self,
        url: str = TESTNET_WS,
        api_key: str | None = None,
        account: str | None = None,
        max_reconnect_delay: float = 30.0,
        heartbeat_interval: float = 15.0,
    ):
        self.url = url
        self.api_key = api_key
        # Wallet pubkey for `account_*` subscriptions. Required to use
        # any private channel; ignored for public channels. One client
        # = one account. To stream multiple accounts, build separate
        # PacificaWebSocket instances (Pacifica has no multi-account
        # multiplexing on a single connection).
        self.account = account
        self._max_reconnect_delay = max_reconnect_delay
        self._heartbeat_interval = heartbeat_interval
        self._callbacks: dict[str, list[Callback]] = {}
        self._subscriptions: set[str] = set()
        self._ws: ClientConnection | None = None
        self._running = False
        self._reconnect_count = 0
        # Lifecycle hooks. Symmetric: every fired on_connect is paired
        # with exactly one on_disconnect when the connection ends. Order
        # of registration is order of invocation. Errors in one callback
        # don't prevent others from running.
        self._on_connect_callbacks: list[LifecycleCallback] = []
        self._on_disconnect_callbacks: list[LifecycleCallback] = []

    def on(self, channel: str, callback: Callback) -> None:
        """Register a callback for a channel."""
        if channel not in self._callbacks:
            self._callbacks[channel] = []
        self._callbacks[channel].append(callback)

    def on_connect(self, callback: LifecycleCallback) -> None:
        """Register a callback fired after each successful WS connect.

        Use cases: wire dependent components (risk engine, hedge engine,
        external feeds) to react to feed-up state. Lets consumers
        distinguish "we're truly online" from "we exist but the data
        feed is dead" without scraping logs or polling.
        """
        self._on_connect_callbacks.append(callback)

    def on_disconnect(self, callback: LifecycleCallback) -> None:
        """Register a callback fired when the WS disconnects (graceful
        or otherwise). Symmetric with on_connect — every fired
        on_connect gets a paired on_disconnect.

        Use cases: surface stale-feed warnings to operators, halt new
        order acceptance, switch to a backup feed.
        """
        self._on_disconnect_callbacks.append(callback)

    async def _fire_lifecycle(self, event: str) -> None:
        """Fire all registered callbacks for a lifecycle event. Sync
        and async callables are both supported (anything returning a
        coroutine gets awaited). One callback failing must not stop
        the others — log and continue."""
        callbacks = (
            self._on_connect_callbacks if event == "connect"
            else self._on_disconnect_callbacks
        )
        for cb in callbacks:
            try:
                result = cb()
                if inspect.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error("Lifecycle callback error on %s: %s", event, e)

    def subscribe(self, *channels: str) -> None:
        """Subscribe to channels.

        If currently connected, dispatches the subscribe message
        immediately for each NEW channel (idempotent: already-known
        channels are skipped). Otherwise the channels are queued and
        sent on the next (re)connect.

        Audit fix: previously this just added to a set — adding a
        subscription while the WS was live silently no-op'd until the
        next reconnect, which could be hours away.
        """
        new_channels = [c for c in channels if c not in self._subscriptions]
        self._subscriptions.update(channels)
        if not new_channels:
            return

        # If we have an open connection, dispatch the subscribe messages
        # now. asyncio.create_task requires a running loop — fine when
        # subscribe() is called from async code, which is the common case
        # (e.g., a callback registering follow-up channels). When called
        # before connect() runs, _ws is None so we skip.
        ws = self._ws
        if ws is None or ws.state.name != "OPEN":
            return
        for ch in new_channels:
            try:
                asyncio.create_task(self._send_subscribe(ch))
            except RuntimeError:
                # No running loop — fall back to next-reconnect path.
                # The channel is already in self._subscriptions.
                logger.debug("subscribe(%s) called outside loop; queued", ch)
                break

    async def connect(self) -> None:
        """Connect and run forever with auto-reconnect.

        Backs off on EVERY end-of-connection — graceful close included.
        Without that, a server-side restart (which closes connections
        cleanly) caused us to busy-loop reconnects with zero delay until
        the server was back. Now both paths share the same exponential-
        backoff-with-jitter behavior.

        The reconnect counter is only reset after a connection has been
        stable for _STABLE_CONNECTION_SECONDS — see _connect_and_listen.
        """
        self._running = True
        while self._running:
            disconnect_reason: str
            try:
                await self._connect_and_listen()
                # Graceful close from the server. Treat the same as a
                # transient drop — back off before reconnect.
                disconnect_reason = "graceful close"
            except Exception as e:
                disconnect_reason = str(e)

            if not self._running:
                break

            # Exponential backoff with jitter ∈ [0.5, 1.5)×. Jitter
            # avoids thundering-herd when many instances reconnect after
            # a shared outage (e.g., Pacifica restart, K8s rollout).
            base = min(2 ** self._reconnect_count, self._max_reconnect_delay)
            delay = base * (0.5 + random.random())
            self._reconnect_count += 1
            logger.warning(
                "WS disconnected (%s). Reconnecting in %.1fs (attempt %d)...",
                disconnect_reason, delay, self._reconnect_count,
            )
            await asyncio.sleep(delay)

    async def disconnect(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()

    async def _connect_and_listen(self) -> None:
        headers = {}
        if self.api_key:
            headers["x-api-key"] = self.api_key

        # Track whether we got far enough to fire on_connect — only then
        # do we owe a paired on_disconnect. Symmetric pairing keeps
        # consumers from receiving an orphan disconnect event without a
        # preceding connect (which can happen if websockets.connect()
        # itself raises before we ever had a live connection).
        fired_connect = False
        try:
            async with websockets.connect(self.url, additional_headers=headers) as ws:
                self._ws = ws
                logger.info(f"WS connected to {self.url}")

                # Fire on_connect BEFORE subscriptions / tasks — gives
                # consumers a chance to register late callbacks or update
                # any "is the feed up" health indicators before traffic
                # starts flowing.
                await self._fire_lifecycle("connect")
                fired_connect = True

                # send all subscriptions
                for channel in self._subscriptions:
                    await self._send_subscribe(channel)

                # Reset the reconnect counter only AFTER the connection has
                # been stable for _STABLE_CONNECTION_SECONDS. Resetting on
                # connect (the previous behavior) defeated the backoff for a
                # flapping connection — every successful connect zeroed the
                # counter, so successive immediate drops always re-tried at
                # the 1s base delay. This task is cancelled if the connection
                # ends before the stability threshold.
                stable_reset = asyncio.create_task(self._reset_after_stable())

                # run listener + heartbeat concurrently
                listener = asyncio.create_task(self._listen(ws))
                heartbeat = asyncio.create_task(self._heartbeat(ws))

                try:
                    done, pending = await asyncio.wait(
                        [listener, heartbeat],
                        return_when=asyncio.FIRST_EXCEPTION,
                    )
                    for task in pending:
                        task.cancel()
                    for task in done:
                        task.result()  # re-raise exceptions
                finally:
                    stable_reset.cancel()
                    listener.cancel()
                    heartbeat.cancel()
        finally:
            self._ws = None
            if fired_connect:
                # Pair the on_connect we already fired with a disconnect.
                # The lifecycle helper swallows callback errors so a
                # buggy handler can't prevent reconnect from proceeding.
                await self._fire_lifecycle("disconnect")

    async def _reset_after_stable(self) -> None:
        """Zero the reconnect counter after the connection has held for
        _STABLE_CONNECTION_SECONDS. Cancelled if the connection ends
        before then — meaning a flapping connection never resets."""
        try:
            await asyncio.sleep(self._STABLE_CONNECTION_SECONDS)
            self._reconnect_count = 0
            logger.debug("[WS] connection stable; backoff counter reset")
        except asyncio.CancelledError:
            pass

    async def _listen(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
                await self._dispatch(msg)
            except json.JSONDecodeError:
                preview = raw[:200]
                if isinstance(preview, bytes):
                    preview = preview.decode("utf-8", errors="replace")
                logger.warning("Invalid JSON from WS: %s", preview)

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        """Route message to registered callbacks."""
        channel = msg.get("channel") or msg.get("method", "")
        data = msg.get("data", msg)

        # try exact match first
        if channel in self._callbacks:
            for cb in self._callbacks[channel]:
                try:
                    await cb(channel, data)
                except Exception as e:
                    logger.error(f"Callback error on {channel}: {e}")

        # wildcard: "orderbook" matches "orderbook.BTC"
        prefix = channel.split(".")[0] if "." in channel else ""
        if prefix and prefix in self._callbacks:
            for cb in self._callbacks[prefix]:
                try:
                    await cb(channel, data)
                except Exception as e:
                    logger.error(f"Callback error on {channel}: {e}")

    async def _send_subscribe(self, channel: str) -> None:
        if not self._ws:
            return
        # Pacifica subscribe shape:
        #   {"method": "subscribe", "params": {"source": "<name>", ...}}
        #
        # The third key depends on the source:
        #   - account_*  → {"account": "<wallet>"}   (private subs)
        #   - <symbol-keyed source>.<SYM>  → {"symbol": "<SYM>"}
        #   - prices, etc.  → no extra key
        #
        # Note: the "book" source also requires an "agg_level" param,
        # which we don't expose here — we don't subscribe to it today.
        if "." in channel:
            source, symbol = channel.split(".", 1)
        else:
            source, symbol = channel, None

        params: dict[str, Any] = {"source": source}

        if source.startswith("account_"):
            # Private subscription — needs the wallet pubkey of the
            # account whose state to stream. Skip-with-warning if the
            # client wasn't constructed with an account (better than
            # sending a malformed subscribe Pacifica silently rejects).
            if not self.account:
                logger.warning(
                    "Skipping subscribe to %s — PacificaWebSocket constructed "
                    "without account=...; private channels require a wallet "
                    "pubkey.", source,
                )
                return
            params["account"] = self.account
        elif symbol:
            params["symbol"] = symbol

        msg = {"method": "subscribe", "params": params}
        await self._ws.send(json.dumps(msg))
        logger.debug(f"Subscribed: {msg}")

    async def _heartbeat(self, ws: ClientConnection) -> None:
        """Send periodic pings to keep connection alive."""
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            try:
                await ws.ping()
            except Exception:
                break  # connection lost, will trigger reconnect

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and self._ws.state.name == "OPEN"
