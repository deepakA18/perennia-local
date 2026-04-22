"""
Demo scenario — scripted walkthrough for hackathon demo day.

Runs: open call → show greeks → wait for funding → close → show P&L breakdown.

Usage: python -m scripts.demo_scenario
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.everlasting import everlasting_price_and_greeks, funding_rate, gamma_scalping_breakeven
from core.strategies import analyze_strategy, bull_call_spread, iron_condor, straddle
from core.types import OptionType
from core.vol_surface import generate_strikes


def main():
    S = 97000.0
    sigma = 0.62

    print("=" * 70)
    print("  EVERLASTING OPTIONS PROTOCOL — DEMO SCENARIO")
    print("=" * 70)

    # 1. Options chain
    print("\n─── 1. OPTIONS CHAIN (BTC) ───")
    strikes = generate_strikes(S)
    print(f"Spot: ${S:,.0f}   Vol: {sigma:.0%}")
    print(f"{'Strike':>10} │ {'Call Bid':>9} {'Call Ask':>9} {'IV':>6} │ {'Put Bid':>9} {'Put Ask':>9}")
    print("─" * 70)

    for K in strikes:
        cp, cg = everlasting_price_and_greeks(S, K, sigma, option_type=OptionType.CALL)
        pp, pg = everlasting_price_and_greeks(S, K, sigma, option_type=OptionType.PUT)
        spread = 0.012
        marker = " ◀ ATM" if abs(K - S) / S < 0.02 else ""
        print(
            f"${K:>9,.0f} │ ${cp*(1-spread/2):>8,.2f} ${cp*(1+spread/2):>8,.2f} {sigma:>5.0%} │"
            f" ${pp*(1-spread/2):>8,.2f} ${pp*(1+spread/2):>8,.2f}{marker}"
        )

    # 2. Buy ATM call
    print("\n─── 2. OPEN POSITION: Long 0.1 BTC ATM Call ───")
    K_atm = min(strikes, key=lambda k: abs(k - S))
    price, greeks = everlasting_price_and_greeks(S, K_atm, sigma, option_type=OptionType.CALL)
    fr = funding_rate(price, S, K_atm, OptionType.CALL)
    print(f"Strike: ${K_atm:,.0f}  Size: 0.1 BTC  Entry: ${price:.2f}")
    print(f"Greeks: Δ={greeks.delta:.4f}  Γ={greeks.gamma:.8f}  Θ=${greeks.theta:.4f}/hr  V={greeks.vega:.4f}")
    print(f"Funding: ${fr:.4f}/hr per contract → ${fr*0.1:.4f}/hr for 0.1 BTC")
    print(f"Hedge: LONG {0.1*greeks.delta:.4f} BTC perp on Pacifica")

    be = gamma_scalping_breakeven(greeks.gamma, S, fr)
    print(f"Gamma scalp break-even vol: {be:.2%}")

    # 3. Strategies
    print("\n─── 3. MULTI-LEG STRATEGIES ───")

    # bull call spread
    legs = bull_call_spread(strikes[2], strikes[4], 0.1)
    analysis = analyze_strategy(S, sigma, legs)
    print(f"\nBull Call Spread: ${strikes[2]:,.0f}/{strikes[4]:,.0f}")
    print(f"  Max loss: ${analysis.max_loss:.2f}  Max profit: ${analysis.max_profit:.2f}")
    print(f"  Margin: ${analysis.margin_required:.2f}  Net Δ: {analysis.net_greeks.delta:.4f}")

    # straddle
    from core.types import Side
    legs = straddle(K_atm, Side.LONG, 0.1)
    analysis = analyze_strategy(S, sigma, legs)
    print(f"\nLong Straddle: ${K_atm:,.0f}")
    print(f"  Max loss: ${analysis.max_loss:.2f}  Net Δ: {analysis.net_greeks.delta:.4f}  Net Γ: {analysis.net_greeks.gamma:.8f}")
    print(f"  Breakevens: {[f'${b:,.0f}' for b in analysis.breakevens]}")

    # iron condor
    legs = iron_condor(strikes[0], strikes[1], strikes[5], strikes[6], 0.1)
    analysis = analyze_strategy(S, sigma, legs)
    print(f"\nIron Condor: ${strikes[0]:,.0f}/{strikes[1]:,.0f}/{strikes[5]:,.0f}/{strikes[6]:,.0f}")
    print(f"  Max loss: ${analysis.max_loss:.2f}  Max profit: ${analysis.max_profit:.2f}")
    print(f"  Margin: ${analysis.margin_required:.2f}  (defined risk)")

    print("\n" + "=" * 70)
    print("  DEMO COMPLETE — Live trading on Pacifica testnet")
    print("=" * 70)


if __name__ == "__main__":
    main()
