"""
Pacifica WebSocket client.

Connects to wss://test-ws.pacifica.fi/ws (testnet) or wss://ws.pacifica.fi/ws (mainnet).
Auto-reconnect with exponential backoff. Heartbeat handling.

Subscriptions:
  - orderbook.{symbol}     → L2 depth
  - trades.{symbol}        → trade feed
  - candle.{symbol}.{tf}   → OHLCV
  - account_positions       → position sync (needs auth)
  - account_orders          → order updates (needs auth)
  - account_trades          → fill confirmations (needs auth)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable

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

# callback type: async fn(channel: str, data: dict)
Callback = Callable[[str, dict[str, Any]], Awaitable[None]]


class PacificaWebSocket:
    """
    Async WebSocket client with auto-reconnect and channel dispatch.

    Usage:
        ws = PacificaWebSocket(url=TESTNET_WS)
        ws.on("orderbook.BTC", handle_orderbook)
        ws.on("trades.BTC", handle_trades)
        await ws.connect()  # blocks, auto-reconnects
    """

    def __init__(
        self,
        url: str = TESTNET_WS,
        api_key: str | None = None,
        max_reconnect_delay: float = 30.0,
        heartbeat_interval: float = 15.0,
    ):
        self.url = url
        self.api_key = api_key
        self._max_reconnect_delay = max_reconnect_delay
        self._heartbeat_interval = heartbeat_interval
        self._callbacks: dict[str, list[Callback]] = {}
        self._subscriptions: set[str] = set()
        self._ws: ClientConnection | None = None
        self._running = False
        self._reconnect_count = 0

    def on(self, channel: str, callback: Callback) -> None:
        """Register a callback for a channel."""
        if channel not in self._callbacks:
            self._callbacks[channel] = []
        self._callbacks[channel].append(callback)

    def subscribe(self, *channels: str) -> None:
        """Queue channels for subscription (sent on connect/reconnect)."""
        self._subscriptions.update(channels)

    async def connect(self) -> None:
        """Connect and run forever with auto-reconnect."""
        self._running = True
        while self._running:
            try:
                await self._connect_and_listen()
            except Exception as e:
                if not self._running:
                    break
                delay = min(2 ** self._reconnect_count, self._max_reconnect_delay)
                self._reconnect_count += 1
                logger.warning(f"WS disconnected: {e}. Reconnecting in {delay:.1f}s...")
                await asyncio.sleep(delay)

    async def disconnect(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()

    async def _connect_and_listen(self) -> None:
        headers = {}
        if self.api_key:
            headers["x-api-key"] = self.api_key

        async with websockets.connect(self.url, additional_headers=headers) as ws:
            self._ws = ws
            self._reconnect_count = 0
            logger.info(f"WS connected to {self.url}")

            # send all subscriptions
            for channel in self._subscriptions:
                await self._send_subscribe(channel)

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
                listener.cancel()
                heartbeat.cancel()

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
        # Pacifica subscribe shape: {"method":"subscribe","params":{"source":"<name>","symbol":"<SYM>"}}.
        # Shorthand strings ("prices", "trades.SOL") translate to that format.
        # Note: the "book" source also requires an "agg_level" param (not exposed here).
        if "." in channel:
            source, symbol = channel.split(".", 1)
        else:
            source, symbol = channel, None
        params: dict[str, Any] = {"source": source}
        if symbol:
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
