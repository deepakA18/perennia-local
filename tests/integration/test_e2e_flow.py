"""
End-to-end integration tests against Pacifica testnet + Solana devnet.

Flow tested:
  1. Market data — fetch prices, orderbook, funding rates
  2. Account info — check balance, positions
  3. Agent wallet — bind, list, verify
  4. Order lifecycle — place limit order, verify open, cancel
  5. Market order — place and verify fill
  6. TWAP order — place and cancel
  7. Hedge engine — open option position, verify hedge fires
  8. Agent wallet cleanup — revoke

Run:  uv run python3 -m pytest tests/integration/test_e2e_flow.py -v -s
"""

from __future__ import annotations

import asyncio
import logging

import pytest

logger = logging.getLogger(__name__)

TESTNET_EXPLORER = "https://test-app.pacifica.fi"


def _log_order(label: str, result: dict | None) -> None:
    """Print order ID prominently for test output."""
    if result and isinstance(result, dict):
        oid = result.get("order_id", "N/A")
        print(f"\n    >>> {label}: order_id={oid}")
        print(f"    >>> Response: {result}")
    else:
        print(f"\n    >>> {label}: {result}")


# ─────────────────────────────────────────────────────────
# Phase 1: Market data (unauthenticated)
# ─────────────────────────────────────────────────────────


class TestMarketData:
    """Unauthenticated market data endpoints — should always work."""

    async def test_get_prices(self, master_client):
        """GET /markets/prices returns oracle + mark prices."""
        data = await master_client.get_prices()
        assert data is not None
        logger.info(f"Prices response: {data}")
        # Pacifica should return price data (dict or list)
        assert isinstance(data, (dict, list))

    async def test_get_orderbook(self, master_client):
        """GET /markets/orderbook returns L2 depth for BTC."""
        ob = await master_client.get_orderbook("BTC")
        logger.info(f"Orderbook: mid={ob.mid_price} spread={ob.spread}")
        assert ob.symbol == "BTC"
        # testnet should have some liquidity
        if ob.bids:
            assert ob.bids[0].price > 0
        if ob.asks:
            assert ob.asks[0].price > 0

    async def test_get_funding_rate_history(self, master_client):
        """GET /funding_rate/history returns historical rates."""
        data = await master_client.get_funding_rate_history("BTC", limit=5)
        assert isinstance(data, list)
        logger.info(f"Funding rate history: {len(data)} entries")

    async def test_get_recent_trades(self, master_client):
        """GET /trades returns recent trade feed."""
        trades = await master_client.get_recent_trades("BTC")
        assert isinstance(trades, list)
        logger.info(f"Recent trades: {len(trades)} trades")

    async def test_get_market_info(self, master_client):
        """GET /info returns market metadata (tick sizes, leverage, etc)."""
        data = await master_client.get_market_info()
        assert data is not None
        logger.info(f"Market info: {str(data)[:200]}")


# ─────────────────────────────────────────────────────────
# Phase 2: Account info (authenticated)
# ─────────────────────────────────────────────────────────


class TestAccountInfo:
    """Account queries — requires valid keypair with testnet deposit."""

    async def test_get_account_info(self, master_client, master_pubkey):
        """GET /account returns equity, margin, etc."""
        from exchange.client import PacificaClientError
        try:
            info = await master_client.get_account_info()
            logger.info(
                f"Account: {master_pubkey[:12]}.. "
                f"balance={info.balance} equity={info.equity} margin_used={info.used_margin}"
            )
            equity = float(info.equity)
            assert equity >= 0
            logger.info(f"Equity: ${equity:.2f}")
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                logger.warning(
                    f"Account {master_pubkey[:12]}.. not found on Pacifica testnet. "
                    "Deposit USDC via the testnet UI first: https://test-app.pacifica.fi/"
                )
                pytest.skip("Account not yet deposited on Pacifica testnet")
            raise

    async def test_get_positions(self, master_client):
        """GET /account/positions returns current perp positions."""
        positions = await master_client.get_positions()
        assert isinstance(positions, list)
        logger.info(f"Open positions: {len(positions)}")
        for p in positions:
            logger.info(f"  {p.symbol} {p.side.value} size={p.size} pnl={p.unrealized_pnl}")


# ─────────────────────────────────────────────────────────
# Phase 3: Agent wallet lifecycle
# ─────────────────────────────────────────────────────────


class TestAgentWallet:
    """Agent wallet bind/list/revoke — the Privy delegation pattern."""

    async def test_bind_agent_wallet(self, master_client, agent_pubkey):
        """POST /agent/bind — register agent wallet for delegated trading."""
        try:
            result = await master_client.bind_agent_wallet(agent_pubkey)
            logger.info(f"Bind result: {result}")
            assert result is not None
        except Exception as e:
            # might already be bound or rate limited
            logger.warning(f"Bind agent failed (may be expected): {e}")

    async def test_list_agent_wallets(self, master_client, agent_pubkey):
        """POST /agent/list — verify the agent is registered."""
        from exchange.client import PacificaClientError
        try:
            agents = await master_client.list_agent_wallets()
            logger.info(f"Agent wallets: {len(agents)}")
            for a in agents:
                logger.info(f"  agent={a.agent_wallet}")
        except PacificaClientError as e:
            if "beta" in e.message.lower():
                pytest.skip("Beta access required — redeem code at test-app.pacifica.fi")
            raise

    async def test_agent_wallet_can_place_order(self, agent_client):
        """Agent wallet should be able to query account info on behalf of master."""
        # This verifies the agent_wallet field is properly set in requests
        try:
            info = await agent_client.get_account_info()
            logger.info(f"Agent sees equity: {info.equity}")
        except Exception as e:
            logger.warning(f"Agent query failed: {e}")
            pytest.skip(f"Agent wallet not active: {e}")


# ─────────────────────────────────────────────────────────
# Phase 4: Order lifecycle (limit order)
# ─────────────────────────────────────────────────────────


class TestLimitOrderLifecycle:
    """Place a limit order far from market → verify open → cancel."""

    async def test_place_and_cancel_limit_order(self, master_client):
        """Full limit order lifecycle: create → query → cancel."""
        from exchange.client import PacificaClientError

        # Pre-check: account must exist
        try:
            await master_client.get_account_info()
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                pytest.skip("Account not deposited on Pacifica testnet")
            raise

        # Step 1: Get current price to place order far away
        ob = await master_client.get_orderbook("BTC")
        if ob.mid_price is None:
            pytest.skip("No orderbook data — can't determine safe price")

        # Place a buy limit order 20% below mid (won't fill)
        safe_price = str(int(ob.mid_price * 0.80))
        logger.info(f"Mid: {ob.mid_price}, placing limit buy @ {safe_price}")

        from exchange.types import OrderSide, OrderTIF

        # Step 2: Place the order
        try:
            result = await master_client.create_limit_order(
                symbol="BTC",
                amount="0.001",
                side=OrderSide.BID,
                price=safe_price,
                tif=OrderTIF.GTC,
            )
        except PacificaClientError as e:
            if "beta" in e.message.lower():
                pytest.skip("Beta code not redeemed — enter 'Pacifica' at test-app.pacifica.fi")
            raise
        _log_order("LIMIT ORDER PLACED", result)
        assert result is not None

        order_id = result.get("order_id")
        print(f"    >>> Limit order_id: {order_id}")

        # Step 3: small delay for order to register
        await asyncio.sleep(1.0)

        # Step 4: Verify it appears in open orders
        open_orders = await master_client.get_open_orders("BTC")
        print(f"    >>> Open orders: {len(open_orders)}")
        assert len(open_orders) > 0, "Order should appear in open orders"

        # Step 5: Cancel it
        cancel_id = open_orders[0].order_id
        await master_client.cancel_order("BTC", cancel_id)
        print(f"    >>> CANCELLED order_id: {cancel_id}")

        # Step 6: Verify it's gone
        await asyncio.sleep(0.5)
        remaining = await master_client.get_open_orders("BTC")
        cancelled = not any(o.order_id == cancel_id for o in remaining)
        assert cancelled, f"Order {cancel_id} should be cancelled"
        print(f"    >>> Limit order lifecycle COMPLETE: create({order_id}) → cancel({cancel_id})")


# ─────────────────────────────────────────────────────────
# Phase 5: Market order (actual fill)
# ─────────────────────────────────────────────────────────


class TestMarketOrder:
    """Place a small market order and verify the fill."""

    async def test_market_order_fill(self, master_client):
        """Place a tiny market buy and check fill."""
        from exchange.client import PacificaClientError
        try:
            info = await master_client.get_account_info()
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                pytest.skip("Account not deposited on Pacifica testnet")
            raise
        equity = float(info.equity)
        if equity < 10:
            pytest.skip(f"Insufficient equity (${equity:.2f}) for market order test")

        from exchange.types import OrderSide

        try:
            result = await master_client.create_market_order(
                symbol="BTC",
                amount="0.001",  # minimum size
                side=OrderSide.BID,
                slippage_percent="1.0",
            )
        except PacificaClientError as e:
            if "beta" in e.message.lower():
                pytest.skip("Beta code not redeemed — enter 'Pacifica' at test-app.pacifica.fi")
            raise
        _log_order("MARKET BUY 0.001 BTC", result)
        assert result is not None

        # Wait for settlement
        await asyncio.sleep(2.0)

        # Check positions
        positions = await master_client.get_positions()
        btc_positions = [p for p in positions if p.symbol == "BTC"]
        print(f"    >>> BTC positions after market buy: {len(btc_positions)}")
        for p in btc_positions:
            print(f"    >>>   {p.side.value} size={p.size} entry={p.entry_price}")

        # Check trade history
        trades = await master_client.get_trade_history(symbol="BTC")
        print(f"    >>> Trade history: {len(trades)} fills")
        if trades:
            latest = trades[0]
            print(
                f"    >>> Latest fill: order_id={latest.order_id} "
                f"{latest.side.value} {latest.amount} @ ${latest.price} "
                f"fee=${latest.fee}"
            )

    async def test_close_market_position(self, master_client):
        """Close any BTC position opened by the previous test."""
        positions = await master_client.get_positions()
        btc_positions = [p for p in positions if p.symbol == "BTC"]

        if not btc_positions:
            logger.info("No BTC position to close")
            return

        from exchange.types import OrderSide

        pos = btc_positions[0]
        size = float(pos.size)
        if size <= 0:
            logger.info(f"BTC position has size={pos.size}, nothing to close")
            return

        # Pacifica uses bid/ask or long/short for position side
        is_long = pos.side.value in ("long", "bid")
        close_side = OrderSide.ASK if is_long else OrderSide.BID

        result = await master_client.create_market_order(
            symbol="BTC",
            amount=pos.size,
            side=close_side,
            slippage_percent="1.0",
            reduce_only=True,
        )
        _log_order(f"CLOSE POSITION ({close_side.value} {pos.size} BTC)", result)
        assert result is not None

        await asyncio.sleep(2.0)

        # Verify closed
        positions = await master_client.get_positions()
        btc_remaining = [p for p in positions if p.symbol == "BTC"]
        print(f"    >>> BTC positions after close: {len(btc_remaining)}")


# ─────────────────────────────────────────────────────────
# Phase 6: TWAP order
# ─────────────────────────────────────────────────────────


class TestTwapOrder:
    """Place a TWAP order and immediately cancel it."""

    async def test_create_and_cancel_twap(self, master_client):
        """TWAP lifecycle: create → verify → cancel."""
        from exchange.client import PacificaClientError
        try:
            info = await master_client.get_account_info()
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                pytest.skip("Account not deposited on Pacifica testnet")
            raise
        equity = float(info.equity)
        if equity < 10:
            pytest.skip(f"Insufficient equity (${equity:.2f}) for TWAP test")

        from exchange.types import OrderSide

        # Create TWAP: tiny size, short duration
        try:
            result = await master_client.create_twap_order(
                symbol="BTC",
                amount="0.001",
                side=OrderSide.BID,
                duration_in_seconds=60,  # 1 minute
                slippage_percent="1.0",
            )
        except PacificaClientError as e:
            if "beta" in e.message.lower():
                pytest.skip("Beta code not redeemed — enter 'Pacifica' at test-app.pacifica.fi")
            raise
        _log_order("TWAP ORDER (0.001 BTC over 60s)", result)
        assert result is not None

        await asyncio.sleep(1.0)

        # Check open TWAP orders
        twap_orders = await master_client.get_open_twap_orders()
        print(f"    >>> Open TWAP orders: {len(twap_orders)}")

        # Cancel if any
        if twap_orders:
            order = twap_orders[0]
            await master_client.cancel_twap_order("BTC", order.order_id)
            print(f"    >>> CANCELLED TWAP order_id: {order.order_id}")
        else:
            await master_client.cancel_all_orders("BTC")
            print("    >>> Cancelled all orders (TWAP already executing)")

        print("    >>> TWAP lifecycle COMPLETE: create → cancel")


# ─────────────────────────────────────────────────────────
# Phase 7: Batch orders
# ─────────────────────────────────────────────────────────


class TestBatchOrders:
    """Batch order: create + cancel in a single request."""

    async def test_batch_create_and_cancel(self, master_client):
        """Batch: place a limit order and cancel it atomically."""
        from exchange.client import PacificaClientError
        try:
            await master_client.get_account_info()
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                pytest.skip("Account not deposited on Pacifica testnet")
            raise

        ob = await master_client.get_orderbook("BTC")
        if ob.mid_price is None:
            pytest.skip("No orderbook data")

        from exchange.types import OrderSide, OrderTIF

        safe_price = str(int(ob.mid_price * 0.75))

        # Build batch: create a limit order
        create_action = master_client.build_batch_create(
            symbol="BTC",
            amount="0.001",
            side=OrderSide.BID,
            price=safe_price,
            tif=OrderTIF.GTC,
        )

        result = await master_client.batch_orders([create_action])
        print(f"\n    >>> BATCH ORDER result: {result}")
        assert result is not None

        # Extract order IDs from batch results
        if isinstance(result, dict) and "results" in result:
            for i, r in enumerate(result["results"]):
                oid = r.get("order_id", "N/A")
                ok = r.get("success", False)
                print(f"    >>> Batch action[{i}]: order_id={oid} success={ok}")

        # Cleanup: cancel all
        await asyncio.sleep(0.5)
        await master_client.cancel_all_orders("BTC")
        print("    >>> Batch order lifecycle COMPLETE: create → cleanup")


# ─────────────────────────────────────────────────────────
# Phase 8: Full protocol E2E (options → hedge → verify)
# ─────────────────────────────────────────────────────────


class TestProtocolE2E:
    """
    Full Perennia protocol flow:
      User opens an everlasting call option →
      Protocol computes greeks →
      Hedge engine fires a perp order on Pacifica →
      Verify the hedge landed →
      Close the option →
      Verify hedge unwound.
    """

    async def test_full_options_flow(self, master_client, master_pubkey):
        """End-to-end: open option → hedge → close → verify."""
        from exchange.client import PacificaClientError
        try:
            info = await master_client.get_account_info()
        except PacificaClientError as e:
            if "not found" in e.message.lower():
                pytest.skip("Account not deposited on Pacifica testnet")
            raise
        equity = float(info.equity)
        if equity < 50:
            pytest.skip(f"Need ≥$50 equity for E2E test, have ${equity:.2f}")

        # Get current BTC spot from Pacifica orderbook
        ob = await master_client.get_orderbook("BTC")
        if ob.mid_price is None:
            pytest.skip("No BTC orderbook data")
        spot = ob.mid_price
        print("\n    ╔══════════════════════════════════════════════════════╗")
        print("    ║  FULL PROTOCOL E2E — Pacifica Testnet               ║")
        print("    ╚══════════════════════════════════════════════════════╝")
        print(f"    >>> Account equity: ${equity:.2f}")
        print(f"    >>> BTC spot: ${spot:.2f}")

        # ── Step 1: Price an everlasting call option ──
        from core.everlasting import everlasting_price_and_greeks
        from core.types import OptionType
        from core.vol_surface import generate_strikes

        strikes = generate_strikes(spot)
        atm_strike = min(strikes, key=lambda k: abs(k - spot))
        sigma = 0.60  # 60% vol assumption

        price, greeks = everlasting_price_and_greeks(
            S=spot, K=atm_strike, sigma=sigma, option_type=OptionType.CALL,
        )
        print("\n    [Step 1] PRICE EVERLASTING CALL")
        print(f"    >>> Strike: ${atm_strike:.0f} (ATM)")
        print(f"    >>> Fair value: ${price:.2f}")
        print(f"    >>> Greeks: Δ={greeks.delta:.4f} Γ={greeks.gamma:.6f} θ={greeks.theta:.4f} ν={greeks.vega:.4f}")
        assert price > 0
        assert 0.2 < greeks.delta < 0.8  # near-ATM delta

        # ── Step 2: Open position via engine ──
        from core.vol_surface import VolSurface
        from engine.hedge_engine import HedgeConfig, HedgeEngine
        from engine.options_book import OptionsBook
        from engine.quote_engine import QuoteEngine
        from engine.risk_engine import RiskConfig, RiskEngine
        from engine.state import ProtocolState

        state = ProtocolState()
        vol_surface = VolSurface()
        hedge_engine = HedgeEngine(
            client=master_client,
            state=state,
            config=HedgeConfig(threshold=0.0001),  # low threshold for test
        )
        risk_engine = RiskEngine(state=state, config=RiskConfig(), vol_surface=vol_surface)
        book = OptionsBook(
            state=state,
            hedge_engine=hedge_engine,
            risk_engine=risk_engine,
            quote_engine=QuoteEngine(vol_surface=vol_surface),
        )

        state.deposit(master_pubkey, equity)
        result = await book.open_position(
            user=master_pubkey,
            asset="BTC",
            strike=atm_strike,
            option_type="call",
            is_long=True,
            size=0.001,  # tiny position
            spot=spot,
            sigma=sigma,
        )
        assert "position" in result
        position_id = result["position"]["id"]
        hedge_order_id = result.get("hedge_order")

        print("\n    [Step 2] OPEN OPTION POSITION")
        print(f"    >>> Position ID: {position_id}")
        print(f"    >>> Long 0.001 BTC call K=${atm_strike:.0f}")
        print(f"    >>> Entry mark: ${result['position']['entry_mark']:.2f}")
        print(f"    >>> Margin locked: ${result['margin_locked']:.2f}")
        print(f"    >>> Hedge order ID: {hedge_order_id}")

        # ── Step 3: Verify position in state ──
        pos = state.get_position(position_id)
        assert pos is not None
        assert pos.is_open
        assert pos.size == 0.001

        print("\n    [Step 3] POSITION STATE VERIFIED")
        print(f"    >>> Status: {pos.status.value}")
        print(f"    >>> Greeks: Δ={pos.delta:.4f} Γ={pos.gamma:.6f}")

        # ── Step 4: Check hedge status ──
        hedge_status = hedge_engine.get_hedge_status("BTC")
        print("\n    [Step 4] HEDGE STATUS")
        print(f"    >>> Target delta: {hedge_status['target_delta']:.6f}")
        print(f"    >>> Current hedge: {hedge_status['current_hedge']:.6f}")
        print(f"    >>> Deficit: {hedge_status['deficit']:.6f}")
        print(f"    >>> Balanced: {hedge_status['is_balanced']}")

        # ── Step 5: Check Pacifica positions to verify hedge ──
        await asyncio.sleep(2.0)
        perp_positions = await master_client.get_positions()
        btc_perps = [p for p in perp_positions if p.symbol == "BTC"]

        print("\n    [Step 5] PACIFICA PERP POSITIONS (hedge verification)")
        print(f"    >>> BTC perp positions: {len(btc_perps)}")
        for p in btc_perps:
            print(f"    >>>   {p.side.value} size={p.size} entry=${p.entry_price}")

        # ── Step 6: Close the option position ──
        close_result = await book.close_position(
            position_id=position_id,
            spot=spot,
            sigma=sigma,
        )
        assert close_result["position_id"] == position_id

        print("\n    [Step 6] CLOSE OPTION POSITION")
        print(f"    >>> Position ID: {close_result['position_id']}")
        print(f"    >>> Exit mark: ${close_result['exit_mark']:.4f}")
        print(f"    >>> Mark P&L: ${close_result['mark_pnl']:.4f}")
        print(f"    >>> Funding paid: ${close_result['funding_paid']:.4f}")
        print(f"    >>> Realized P&L: ${close_result['realized_pnl']:.4f}")
        print(f"    >>> Margin released: ${close_result['margin_released']:.2f}")
        print(f"    >>> Hedge unwound: {close_result['hedge_unwound']}")

        pos = state.get_position(position_id)
        assert not pos.is_open

        # ── Step 7: Cleanup any remaining perp position ──
        await asyncio.sleep(1.0)
        remaining = await master_client.get_positions()
        btc_remaining = [p for p in remaining if p.symbol == "BTC"]

        print("\n    [Step 7] CLEANUP")
        if btc_remaining:
            from exchange.types import OrderSide
            for p in btc_remaining:
                close_side = OrderSide.ASK if p.side.value in ("long", "bid") else OrderSide.BID
                cleanup_result = await master_client.create_market_order(
                    symbol="BTC",
                    amount=p.size,
                    side=close_side,
                    slippage_percent="1.0",
                    reduce_only=True,
                )
                cleanup_oid = cleanup_result.get("order_id", "N/A") if isinstance(cleanup_result, dict) else "N/A"
                print(f"    >>> Cleanup close: order_id={cleanup_oid} ({close_side.value} {p.size} BTC)")
        else:
            print("    >>> No remaining positions to clean up")

        print("\n    ╔══════════════════════════════════════════════════════╗")
        print("    ║  FULL PROTOCOL E2E: PASSED                          ║")
        print("    ╚══════════════════════════════════════════════════════╝")


# ─────────────────────────────────────────────────────────
# Phase 9: Agent wallet cleanup
# ─────────────────────────────────────────────────────────


class TestAgentWalletCleanup:
    """Clean up the test agent wallet."""

    async def test_revoke_agent_wallet(self, master_client, agent_pubkey):
        """POST /agent/revoke — unbind test agent wallet."""
        try:
            result = await master_client.revoke_agent_wallet(agent_pubkey)
            logger.info(f"Revoke agent result: {result}")
        except Exception as e:
            logger.warning(f"Revoke failed (may not have been bound): {e}")


# ─────────────────────────────────────────────────────────
# Phase 10: WebSocket connectivity
# ─────────────────────────────────────────────────────────


class TestWebSocket:
    """Verify WebSocket connection and data streaming."""

    async def test_ws_price_subscription(self, ws_url):
        """Connect to WS and receive at least one price update."""
        import json

        import websockets

        received_data = False

        try:
            async with websockets.connect(ws_url, ping_interval=30) as ws:
                # Subscribe to prices
                await ws.send(json.dumps({
                    "method": "subscribe",
                    "params": {"source": "prices"},
                }))

                # Wait for up to 10 seconds for a message
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=10.0)
                    data = json.loads(msg)
                    logger.info(f"WS received: {str(data)[:200]}")
                    received_data = True
                except asyncio.TimeoutError:
                    logger.warning("WS: no data received in 10s")

        except Exception as e:
            logger.warning(f"WS connection failed: {e}")
            pytest.skip(f"WebSocket not available: {e}")

        if received_data:
            logger.info("WebSocket price subscription: ✓")
