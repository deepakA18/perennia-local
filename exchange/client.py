"""
Pacifica async REST client.

Full API coverage aligned with the official Pacifica Python SDK.
Builder code injected on every order. Agent wallet support for delegated signing.

Uses httpx for async HTTP. Retry logic on transient failures.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Self, cast

import httpx
from solders.keypair import Keypair

from exchange.constants import (
    DEFAULT_EXPIRY_WINDOW,
    ORDER_EXPIRY_WINDOW,
    TESTNET_REST_URL,
)
from exchange.signer import sign_payload
from exchange.types import (
    AccountInfo,
    AgentWallet,
    BatchAction,
    BatchActionType,
    BuilderCodeApproval,
    OrderbookSnapshot,
    OrderSide,
    OrderTIF,
    PacificaFill,
    PacificaOrder,
    PacificaPosition,
    PacificaTwapOrder,
)

logger = logging.getLogger(__name__)

# Keep legacy aliases for backwards compat with deps.py
TESTNET_URL = TESTNET_REST_URL
MAINNET_URL = "https://api.pacifica.fi/api/v1"


class PacificaClientError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(f"[{status}] {code}: {message}")


class PacificaClient:
    """
    Async REST client for Pacifica exchange.

    All authenticated requests are signed via Ed25519.
    All order requests include builder_code if configured.

    Agent wallet mode:
      Pass master_pubkey to operate as an agent wallet.
      The keypair signs, but account=master_pubkey in all requests.
    """

    def __init__(
        self,
        keypair: Keypair,
        builder_code: str | None = None,
        builder_address: str | None = None,
        base_url: str = TESTNET_URL,
        timeout: float = 10.0,
        max_retries: int = 3,
        master_pubkey: str | None = None,
    ):
        self.keypair = keypair
        self.builder_code = builder_code
        self.builder_address = builder_address
        self.base_url = base_url.rstrip("/")
        self._master_pubkey = master_pubkey
        # account = master if agent mode, else signer's own key
        self.account = master_pubkey or str(keypair.pubkey())
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            headers={"Content-Type": "application/json"},
        )
        self._max_retries = max_retries

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    # ── internal helpers ──

    async def _post(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST with retry on 5xx / network errors."""
        last_exc: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = await self._client.post(endpoint, json=payload)
                try:
                    data = resp.json()
                except Exception:
                    data = resp.text

                if resp.status_code >= 400:
                    if isinstance(data, dict):
                        err = data.get("error") or {}
                        if isinstance(err, dict):
                            code = err.get("code", str(resp.status_code))
                            message = err.get("message", resp.text)
                        else:
                            code = str(data.get("code", resp.status_code))
                            message = str(err)
                    else:
                        code = str(resp.status_code)
                        message = str(data)
                    raise PacificaClientError(
                        status=resp.status_code,
                        code=code,
                        message=message,
                    )

                # Pacifica wraps responses in {"success": true, "data": ...}
                if isinstance(data, dict) and "data" in data and "success" in data:
                    return cast(dict[str, Any], data["data"])
                if isinstance(data, dict):
                    return cast(dict[str, Any], data)
                return {"result": data}

            except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout) as e:
                last_exc = e
                logger.warning(f"Retry {attempt+1}/{self._max_retries}: {e}")
                continue
            except PacificaClientError:
                raise  # don't retry 4xx

        raise last_exc or Exception("Max retries exceeded")

    async def _get(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        resp = await self._client.get(endpoint, params=params)
        try:
            data = resp.json()
        except Exception:
            data = resp.text

        if resp.status_code >= 400:
            if isinstance(data, dict):
                err = data.get("error") or {}
                if isinstance(err, dict):
                    code = err.get("code", str(resp.status_code))
                    message = err.get("message", resp.text)
                else:
                    code = str(data.get("code", resp.status_code))
                    message = str(err)
            else:
                code = str(resp.status_code)
                message = str(data)
            raise PacificaClientError(
                status=resp.status_code,
                code=code,
                message=message,
            )

        # Pacifica wraps responses in {"success": true, "data": ...}
        if isinstance(data, dict) and "data" in data and "success" in data:
            return data["data"]
        return data

    def _signed_payload(
        self,
        operation_type: str,
        data: dict[str, Any],
        expiry_window: int = DEFAULT_EXPIRY_WINDOW,
    ) -> dict[str, Any]:
        return sign_payload(
            keypair=self.keypair,
            operation_type=operation_type,
            operation_data=data,
            expiry_window=expiry_window,
            master_pubkey=self._master_pubkey,
        )

    def _inject_builder_code(self, data: dict[str, Any]) -> dict[str, Any]:
        """Inject builder code and fee recipient address into operation data if configured."""
        if self.builder_code:
            data["builder_code"] = self.builder_code
        if self.builder_address:
            data["builder_address"] = self.builder_address
        return data

    # ── market data (unauthenticated) ──

    async def get_prices(self) -> Any:
        """GET /info/prices — oracle + mark + mid prices, funding, OI, 24h vol."""
        return await self._get("/info/prices")

    async def get_market_info(self) -> Any:
        """GET /info — market metadata: tick/lot sizes, leverage, funding rates."""
        return await self._get("/info")

    async def get_orderbook(self, symbol: str, agg_level: int = 1) -> OrderbookSnapshot:
        """GET /book — L2 orderbook (10 levels bid/ask)."""
        data = await self._get("/book", {"symbol": symbol, "agg_level": agg_level})
        return OrderbookSnapshot.from_dict(data, symbol=symbol)

    # ── account (authenticated) ──

    async def get_account_info(self) -> AccountInfo:
        """GET /account — balance, fees, equity, margin."""
        data = await self._get("/account", {"account": self.account})
        return AccountInfo.from_dict(data)

    async def get_positions(self) -> list[PacificaPosition]:
        """GET /positions — open positions."""
        data = await self._get("/positions", {"account": self.account})
        if isinstance(data, list):
            return [PacificaPosition.from_dict(p) for p in data]
        return []

    # ── trading ──

    async def create_market_order(
        self,
        symbol: str,
        amount: str,
        side: OrderSide,
        slippage_percent: str = "0.5",
        reduce_only: bool = False,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """POST /orders/create_market"""
        data = self._inject_builder_code({
            "symbol": symbol,
            "amount": amount,
            "side": side.value,
            "slippage_percent": slippage_percent,
            "reduce_only": reduce_only,
            "client_order_id": client_order_id or str(uuid.uuid4()),
        })
        payload = self._signed_payload("create_market_order", data, expiry_window=ORDER_EXPIRY_WINDOW)
        logger.info(f"Market order: {side.value} {amount} {symbol}")
        return await self._post("/orders/create_market", payload)

    async def create_limit_order(
        self,
        symbol: str,
        amount: str,
        side: OrderSide,
        price: str,
        tif: OrderTIF = OrderTIF.GTC,
        reduce_only: bool = False,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """POST /orders/create"""
        data = self._inject_builder_code({
            "symbol": symbol,
            "amount": amount,
            "side": side.value,
            "price": price,
            "tif": tif.value,
            "reduce_only": reduce_only,
            "client_order_id": client_order_id or str(uuid.uuid4()),
        })
        payload = self._signed_payload("create_order", data, expiry_window=ORDER_EXPIRY_WINDOW)
        logger.info(f"Limit order: {side.value} {amount} {symbol} @ {price} ({tif.value})")
        return await self._post("/orders/create", payload)

    async def create_stop_order(
        self,
        symbol: str,
        side: str,
        stop_price: str,
        limit_price: str,
        amount: str,
        reduce_only: bool = True,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """POST /orders/stop/create"""
        data = self._inject_builder_code({
            "symbol": symbol,
            "side": side,
            "reduce_only": reduce_only,
            "stop_order": {
                "stop_price": stop_price,
                "limit_price": limit_price,
                "amount": amount,
                "client_order_id": client_order_id or str(uuid.uuid4()),
            },
        })
        payload = self._signed_payload("create_stop_order", data, expiry_window=ORDER_EXPIRY_WINDOW)
        return await self._post("/orders/stop/create", payload)

    async def set_position_tpsl(
        self,
        symbol: str,
        side: OrderSide,
        take_profit: dict[str, str] | None = None,
        stop_loss: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """POST /positions/tpsl"""
        data: dict[str, Any] = {
            "symbol": symbol,
            "side": side.value,
        }
        if take_profit:
            data["take_profit"] = take_profit
        if stop_loss:
            data["stop_loss"] = stop_loss
        data = self._inject_builder_code(data)
        payload = self._signed_payload("set_position_tpsl", data, expiry_window=ORDER_EXPIRY_WINDOW)
        return await self._post("/positions/tpsl", payload)

    async def cancel_order(self, symbol: str, order_id: int) -> dict[str, Any]:
        """POST /orders/cancel"""
        data = {"symbol": symbol, "order_id": order_id}
        payload = self._signed_payload("cancel_order", data)
        return await self._post("/orders/cancel", payload)

    async def cancel_all_orders(
        self, symbol: str | None = None, exclude_reduce_only: bool = False,
    ) -> dict[str, Any]:
        """POST /orders/cancel_all"""
        data: dict[str, Any] = {
            "all_symbols": symbol is None,
            "exclude_reduce_only": exclude_reduce_only,
        }
        if symbol:
            data["symbol"] = symbol
        payload = self._signed_payload("cancel_all_orders", data)
        return await self._post("/orders/cancel_all", payload)

    async def cancel_stop_order(self, symbol: str, order_id: int) -> dict[str, Any]:
        """POST /orders/stop/cancel"""
        data = {"symbol": symbol, "order_id": order_id}
        payload = self._signed_payload("cancel_stop_order", data)
        return await self._post("/orders/stop/cancel", payload)

    # ── account management ──

    async def update_leverage(self, symbol: str, leverage: str) -> dict[str, Any]:
        """POST /account/leverage"""
        data = {"symbol": symbol, "leverage": leverage}
        payload = self._signed_payload("update_leverage", data)
        return await self._post("/account/leverage", payload)

    async def update_margin_mode(self, symbol: str, mode: str) -> dict[str, Any]:
        """POST /account/margin"""
        data = {"symbol": symbol, "margin_mode": mode}
        payload = self._signed_payload("update_margin_mode", data)
        return await self._post("/account/margin", payload)

    # ── builder code ──

    async def approve_builder_code(
        self, builder_code: str, max_fee_rate: str = "0.001"
    ) -> dict[str, Any]:
        """POST /account/builder_codes/approve"""
        data = {"builder_code": builder_code, "max_fee_rate": max_fee_rate}
        payload = self._signed_payload("approve_builder_code", data)
        return await self._post("/account/builder_codes/approve", payload)

    async def get_builder_approvals(self) -> list[BuilderCodeApproval]:
        """GET /account/builder_codes/approvals"""
        data = await self._get(
            "/account/builder_codes/approvals", {"account": self.account}
        )
        if isinstance(data, list):
            return [BuilderCodeApproval.from_dict(a) for a in data]
        return []

    async def revoke_builder_code(self, builder_code: str) -> dict[str, Any]:
        """POST /account/builder_codes/revoke"""
        data = {"builder_code": builder_code}
        payload = self._signed_payload("revoke_builder_code", data)
        return await self._post("/account/builder_codes/revoke", payload)

    async def update_builder_fee_rate(
        self, builder_code: str, fee_rate: str
    ) -> dict[str, Any]:
        """POST /builder/update_fee_rate"""
        data = {"builder_code": builder_code, "fee_rate": fee_rate}
        payload = self._signed_payload("update_builder_code_fee_rate", data)
        return await self._post("/builder/update_fee_rate", payload)

    async def set_builder_fee_recipient(
        self, builder_code: str, fee_recipient: str
    ) -> dict[str, Any]:
        """POST /builder/update_fee_recipient — set the wallet that collects builder fees."""
        data = {"builder_code": builder_code, "fee_recipient": fee_recipient}
        payload = self._signed_payload("update_builder_fee_recipient", data)
        return await self._post("/builder/update_fee_recipient", payload)

    # ── query endpoints ──

    async def get_open_orders(self, symbol: str | None = None) -> list[PacificaOrder]:
        """GET /orders — open orders."""
        params: dict[str, str] = {"account": self.account}
        if symbol:
            params["symbol"] = symbol
        data = await self._get("/orders", params)
        if isinstance(data, list):
            return [PacificaOrder.from_dict(o) for o in data]
        return []

    async def get_order_history(
        self, symbol: str | None = None, limit: int = 100
    ) -> list[PacificaOrder]:
        """GET /orders/history — historical orders."""
        params: dict[str, str] = {"account": self.account, "limit": str(limit)}
        if symbol:
            params["symbol"] = symbol
        data = await self._get("/orders/history", params)
        if isinstance(data, list):
            return [PacificaOrder.from_dict(o) for o in data]
        return []

    async def get_trade_history(
        self, symbol: str | None = None, builder_code: str | None = None
    ) -> list[PacificaFill]:
        """GET /trades/history — fill history."""
        params: dict[str, str] = {"account": self.account}
        if symbol:
            params["symbol"] = symbol
        if builder_code:
            params["builder_code"] = builder_code
        data = await self._get("/trades/history", params)
        if isinstance(data, list):
            return [PacificaFill.from_dict(t) for t in data]
        return []

    async def get_builder_trades(self, builder_code: str) -> list[PacificaFill]:
        data = await self._get("/builder/trades", {"builder_code": builder_code})
        if isinstance(data, list):
            return [PacificaFill.from_dict(t) for t in data]
        return []

    # ── agent wallet management ──
    # These are signed by the MASTER keypair (not the agent).
    # Use a PacificaClient initialized with the master keypair.

    async def bind_agent_wallet(self, agent_wallet_pubkey: str) -> dict[str, Any]:
        """
        POST /agent/bind — Register an agent wallet for delegated trading.

        The agent wallet can then sign orders on behalf of this account.
        This is the Privy agent wallet pattern: user binds, server executes.
        """
        data = {"agent_wallet": agent_wallet_pubkey}
        payload = self._signed_payload("bind_agent_wallet", data)
        logger.info(f"Binding agent wallet: {agent_wallet_pubkey[:12]}...")
        return await self._post("/agent/bind", payload)

    async def list_agent_wallets(self) -> list[AgentWallet]:
        """POST /agent/list — List all bound agent wallets."""
        data: dict[str, Any] = {}
        payload = self._signed_payload("list_agent_wallets", data)
        result = await self._post("/agent/list", payload)
        if isinstance(result, list):
            return [AgentWallet.from_dict(a) for a in result]
        # some endpoints wrap in a key
        agents = result.get("agent_wallets", result.get("data", []))
        if isinstance(agents, list):
            return [AgentWallet.from_dict(a) for a in agents]
        return []

    async def revoke_agent_wallet(self, agent_wallet_pubkey: str) -> dict[str, Any]:
        """POST /agent/revoke — Revoke a specific agent wallet."""
        data = {"agent_wallet": agent_wallet_pubkey}
        payload = self._signed_payload("revoke_agent_wallet", data)
        logger.info(f"Revoking agent wallet: {agent_wallet_pubkey[:12]}...")
        return await self._post("/agent/revoke", payload)

    async def revoke_all_agent_wallets(self) -> dict[str, Any]:
        """POST /agent/revoke_all — Revoke all agent wallets."""
        data: dict[str, Any] = {}
        payload = self._signed_payload("revoke_all_agent_wallets", data)
        return await self._post("/agent/revoke_all", payload)

    # ── TWAP orders ──

    async def create_twap_order(
        self,
        symbol: str,
        amount: str,
        side: OrderSide,
        duration_in_seconds: int,
        slippage_percent: str = "0.5",
        reduce_only: bool = False,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """
        POST /orders/twap/create — Native TWAP order.

        Pacifica splits the order into sub-orders over the duration.
        Better than manual TWAP splitting in hedge engine for large rebalances.

        duration_in_seconds: 30 * (num_sub_orders - 1), e.g. 180 for ~7 sub-orders.
        """
        data = self._inject_builder_code({
            "symbol": symbol,
            "amount": amount,
            "side": side.value,
            "slippage_percent": slippage_percent,
            "duration_in_seconds": duration_in_seconds,
            "reduce_only": reduce_only,
            "client_order_id": client_order_id or str(uuid.uuid4()),
        })
        payload = self._signed_payload("create_twap_order", data, expiry_window=ORDER_EXPIRY_WINDOW)
        logger.info(f"TWAP order: {side.value} {amount} {symbol} over {duration_in_seconds}s")
        return await self._post("/orders/twap/create", payload)

    async def cancel_twap_order(self, symbol: str, order_id: int) -> dict[str, Any]:
        """POST /orders/twap/cancel"""
        data = {"symbol": symbol, "order_id": order_id}
        payload = self._signed_payload("cancel_twap_order", data)
        return await self._post("/orders/twap/cancel", payload)

    async def get_open_twap_orders(self) -> list[PacificaTwapOrder]:
        """GET /orders/twap — List open TWAP orders (unauthenticated)."""
        data = await self._get("/orders/twap", {"account": self.account})
        if isinstance(data, list):
            return [PacificaTwapOrder.from_dict(o) for o in data]
        return []

    async def get_twap_order_history(self) -> list[PacificaTwapOrder]:
        """GET /orders/twap/history — TWAP order history (unauthenticated)."""
        data = await self._get("/orders/twap/history", {"account": self.account})
        if isinstance(data, list):
            return [PacificaTwapOrder.from_dict(o) for o in data]
        return []

    # ── batch orders ──

    async def batch_orders(self, actions: list[BatchAction]) -> dict[str, Any]:
        """
        POST /orders/batch — Execute multiple order actions atomically.

        Each action is independently signed. Useful for:
          - Cancel old hedge + place new hedge in one request
          - Multiple limit orders across strikes
        """
        request_list = []
        for action in actions:
            request_list.append({
                "type": action.action_type.value,
                "data": action.data,
            })

        logger.info(f"Batch order: {len(actions)} actions")
        return await self._post("/orders/batch", {"actions": request_list})

    def build_batch_create(
        self,
        symbol: str,
        amount: str,
        side: OrderSide,
        price: str,
        tif: OrderTIF = OrderTIF.GTC,
        reduce_only: bool = False,
    ) -> BatchAction:
        """Build a signed Create action for batch_orders()."""
        data = self._inject_builder_code({
            "symbol": symbol,
            "amount": amount,
            "side": side.value,
            "price": price,
            "tif": tif.value,
            "reduce_only": reduce_only,
            "client_order_id": str(uuid.uuid4()),
        })
        payload = self._signed_payload("create_order", data, expiry_window=ORDER_EXPIRY_WINDOW)
        return BatchAction(action_type=BatchActionType.CREATE, data=payload)

    def build_batch_cancel(self, symbol: str, order_id: int) -> BatchAction:
        """Build a signed Cancel action for batch_orders()."""
        data = {"symbol": symbol, "order_id": order_id}
        payload = self._signed_payload("cancel_order", data)
        return BatchAction(action_type=BatchActionType.CANCEL, data=payload)

    # ── additional market data ──

    async def get_recent_trades(self, symbol: str) -> list[dict[str, Any]]:
        """GET /trades — Recent trades for a symbol (unauthenticated)."""
        data = await self._get("/trades", {"symbol": symbol})
        return data if isinstance(data, list) else []

    async def get_funding_rate_history(
        self, symbol: str, limit: int = 100
    ) -> list[dict[str, Any]]:
        """GET /funding_rate/history — Historical funding rates."""
        data = await self._get(
            "/funding_rate/history", {"symbol": symbol, "limit": str(limit)}
        )
        return data if isinstance(data, list) else []

    async def get_funding_history(self, limit: int = 100) -> list[dict[str, Any]]:
        """GET /funding/history — Account funding payment history."""
        data = await self._get(
            "/funding/history", {"account": self.account, "limit": str(limit)}
        )
        return data if isinstance(data, list) else []

    async def get_kline(
        self, symbol: str, interval: str, start_time: int, end_time: int | None = None,
    ) -> list[dict[str, Any]]:
        """GET /kline — OHLCV candles."""
        params: dict[str, str] = {
            "symbol": symbol,
            "interval": interval,
            "start_time": str(start_time),
        }
        if end_time:
            params["end_time"] = str(end_time)
        data = await self._get("/kline", params)
        return data if isinstance(data, list) else []
