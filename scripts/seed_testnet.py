"""
Seed testnet — connect to Pacifica testnet, verify connectivity,
approve builder code, place test order.

Usage: python -m scripts.seed_testnet
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from exchange.client import TESTNET_URL, PacificaClient
from exchange.signer import get_public_key, load_keypair


async def main():
    pk = os.getenv("PACIFICA_PRIVATE_KEY")
    if not pk:
        print("ERROR: Set PACIFICA_PRIVATE_KEY env var")
        print("  export PACIFICA_PRIVATE_KEY='your_base58_private_key'")
        return

    builder_code = os.getenv("BUILDER_CODE", "EVRLST")
    keypair = load_keypair(pk)
    pubkey = get_public_key(keypair)

    print(f"Account: {pubkey}")
    print(f"Builder code: {builder_code}")
    print(f"API: {TESTNET_URL}")
    print()

    async with PacificaClient(keypair=keypair, builder_code=builder_code, base_url=TESTNET_URL) as client:

        # 1. check account
        print("─── Account Info ───")
        try:
            info = await client.get_account_info()
            print(f"  Equity: {info.equity}")
            print(f"  Available margin: {info.available_margin}")
            print(f"  Used margin: {info.used_margin}")
        except Exception as e:
            print(f"  Failed: {e}")

        # 2. check positions
        print("\n─── Current Positions ───")
        try:
            positions = await client.get_positions()
            if positions:
                for p in positions:
                    print(f"  {p.symbol} {p.side.value} {p.size} @ {p.entry_price}")
            else:
                print("  No open positions")
        except Exception as e:
            print(f"  Failed: {e}")

        # 3. check builder code approvals
        print("\n─── Builder Code ───")
        try:
            approvals = await client.get_builder_approvals()
            if approvals:
                for a in approvals:
                    print(f"  Approved: {a.builder_code} (max_fee: {a.max_fee_rate})")
            else:
                print("  No builder codes approved")
                print(f"  Approving {builder_code}...")
                try:
                    result = await client.approve_builder_code(builder_code, "0.001")
                    print(f"  Approved: {result}")
                except Exception as e:
                    print(f"  Approval failed: {e}")
        except Exception as e:
            print(f"  Failed: {e}")

        # 4. get prices
        print("\n─── Market Prices ───")
        try:
            prices = await client.get_prices()
            if isinstance(prices, dict):
                for symbol in ["BTC", "ETH", "SOL"]:
                    p = prices.get(symbol, {})
                    print(f"  {symbol}: oracle={p.get('oracle_price', '?')} mark={p.get('mark_price', '?')}")
            else:
                print(f"  Raw: {str(prices)[:200]}")
        except Exception as e:
            print(f"  Failed: {e}")

        # 5. test order (optional — uncomment to place a tiny test order)
        # print("\n─── Test Order ───")
        # try:
        #     result = await client.create_market_order(
        #         symbol="BTC",
        #         amount="0.001",
        #         side=OrderSide.BID,
        #         slippage_percent="1.0",
        #     )
        #     print(f"  Order placed: {result}")
        # except Exception as e:
        #     print(f"  Failed: {e}")

    print("\n✓ Seed complete")


if __name__ == "__main__":
    asyncio.run(main())
