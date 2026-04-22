# Perennia — Demo Video Script
### Pacifica Hackathon | Track: DeFi Composability

---

> **Before you hit record:**
> - Seed the testnet: `python scripts/seed_testnet.py` — get 2-3 positions open, one with funding history
> - Have the terminal visible in a split pane showing engine logs ticking every 5s
> - Talk like you're explaining this to a smart friend who trades perps but hasn't seen your project
> - When you pause to click something, keep talking — silence kills demo videos
> - The live walkthrough is the most important section — spend your energy there

---

## 1 — Problem & Idea (40 seconds)

*[Screen: App already open, a position visible in the positions panel]*

> "This is an ETH put option. I bought it here on Perennia.
> It has no expiry date.
> I'm not rolling it next Friday. I'm not rolling it next month.
> It just sits here, settling funding every hour, until I decide to close it.
>
> That's the idea — but let me explain why it matters.
>
> Every DeFi options protocol today runs on dated expiries.
> Weeklies, monthlies, quarterlies — each with its own liquidity pool.
> A protocol with five million in TVL might spread that across dozens of expiries.
> Liquidity is thin everywhere.
>
> And near expiry, gamma spikes. Spreads blow out. Hedging breaks.
> On top of that, every protocol depends on Chainlink or Pyth for pricing —
> that's a centralized dependency at the heart of a decentralized product.
>
> Perennia removes all three problems:
> no expiry fragmentation, no gamma blow-up, and no external oracle."

---

## 2 — Solution Overview (40 seconds)

*[Screen: Stay on the app — or briefly show the architecture diagram]*

> "Perennia is a perpetual options protocol built on top of Pacifica.
>
> It uses the everlasting options model from a 2021 Paradigm research paper.
> Instead of a fixed expiry, options are priced as a weighted series of Black-Scholes values
> across tiny time horizons. The result is that gamma stays constant —
> no blow-up, no pin risk — which makes automated market making possible.
>
> Four engine loops run continuously in the background:
> pricing every strike, hedging delta on Pacifica's perps every 5 seconds,
> checking risk across 12 stress scenarios, and settling funding every hour.
>
> Pacifica isn't a thin integration. It's the pricing source, the hedging venue,
> and the revenue stream — all at once.
>
> Let me show you."

---

## 3 — Live Product Walkthrough (2.5-3 minutes)

*[Screen: App running on testnet — move smoothly, keep talking while clicking]*

> **This is the most important section. Show it working.**

---

### Login & Deposit (30 seconds)

*[Screen: Login screen → Privy prompt → dashboard]*

> "You connect with any Solana wallet or just your email.
> Privy handles wallet creation for new users.
>
> We use a master/agent wallet split.
> Your master wallet is yours — the private key never touches our server.
> The backend creates a second agent wallet that can only sign hedge orders on Pacifica.
> It can't withdraw, it can't transfer.
> You keep full custody. The protocol hedges on your behalf.
>
> Depositing is one transaction — USDC on Solana.
> Once it lands, collateral shows up here. Everything updates in real time."

---

### Options Chain (35 seconds)

*[Screen: Options chain panel — zoom into the strikes grid]*

> "The options chain refreshes every 5 seconds.
> Puts on the left, calls on the right, at-the-money in the center.
> Each strike shows bid, ask, implied vol, and the full Greeks.
>
> Notice the spread widens in the wings — the protocol charges more
> where it has less confidence in the hedge.
>
> And the IV column has a slight upward skew on calls right now.
> That's because Pacifica's funding rate is positive — a bullish signal.
> Our vol surface picks that up directly from Pacifica's data. No oracle involved.
>
> You can switch between BTC, ETH, SOL, HYPE — each with its own vol surface."

---

### Placing a Trade (40 seconds)

*[Screen: Click a strike to open the order panel]*

> "I'll click this ETH 3500 call. The order panel fills in automatically.
>
> I can see the premium, my delta, required margin,
> and projected funding per hour — that's my ongoing cost.
>
> Market orders, limit orders, stop orders, stop-limits — all supported.
> The engine checks resting orders every 5 seconds against the current mark.
>
> I'll submit a market order.
>
> And there — position is open. Delta is showing. P&L is ticking.
>
> Now watch — under the hood, the HedgeEngine saw this new position
> added delta to the book. Within five seconds,
> it sends a short perp order to Pacifica to offset it.
> You can see the hedge log firing right here in the terminal."

*[Screen: Point to the terminal pane showing the hedge log tick]*

---

### Strategy Builder (35 seconds)

*[Screen: Strategy Builder tab — select Iron Condor]*

> "For multi-leg positions, there's the strategy builder.
>
> I'll pick Iron Condor — profits when ETH stays in a range.
> Perennia auto-selects the four legs.
> Payoff diagram shows immediately — profit zone, breakevens, loss on the wings.
> Net Greeks summed across all legs.
>
> Margin is calculated as the max possible loss, not naked margin.
> That matters for defined-risk spreads.
>
> 15 strategies total — straddles, strangles, butterflies, spreads —
> all with payoff preview before you commit."

---

### Funding & Risk (30 seconds)

*[Screen: Funding panel → then hover over position for margin details]*

> "The funding panel shows the countdown to the next hourly settlement.
> For each position — accumulated funding, current rate, projected payment.
> Longs pay, shorts receive. Full history and audit trail.
>
> On risk: SPAN-style margin running 12 scenarios every 5 seconds.
> Warning at 75%, close-only at 30%, forced liquidation at 15%.
> Portfolio-level circuit breakers on delta, open interest, and vol spikes.
> All live, all running right now."

---

## 4 — Pacifica Integration (50 seconds)

*[Screen: Briefly show `engine/hedge_engine.py` — real code — then back to app/terminal]*

> "Pacifica isn't an add-on. It's embedded in three layers of the protocol.
>
> **First — pricing.**
> Every 5 seconds we receive a WebSocket tick from Pacifica:
> trade fills, funding rate, open interest.
> From that we build the entire vol surface.
> Pacifica's market is the oracle. No Chainlink. No Pyth.
>
> **Second — hedging.**
> The HedgeEngine aggregates net delta across all open options every 5 seconds.
> If the deficit is meaningful, it fires a perp order to Pacifica.
> Short to hedge long options, long to hedge short options.
> Large rebalances get split into TWAP slices to avoid market impact.
>
> **Third — revenue.**
> Every hedge order carries our builder code: `EVRLST`.
> That earns a rebate from Pacifica on every fill.
> The protocol generates revenue just from doing its own risk management.
>
> Pacifica is the pricing source, the hedging venue, and the revenue stream."

---

## 5 — Value & Impact (30 seconds)

*[Screen: Full UI with open positions and P&L]*

> "Three types of users benefit from this.
>
> The hedger — buys a perpetual put and holds it. No rolling. Close when you want.
>
> The vol trader — expresses a view with multi-leg strategies
> without hunting liquidity across six expiry buckets.
>
> The yield seeker — sells options, earns funding income.
> Same economics as selling perps, but with more control.
>
> What sets Perennia apart isn't the interface —
> it's that Pacifica powers everything under it."

---

## 6 — What's Next (25 seconds)

*[Screen: Stay on app]*

> "Today Perennia runs as a centralized backend — that's what you prove in a hackathon.
>
> Next step: decentralized LP vaults.
> Anyone deposits USDC, the vault market-makes autonomously,
> hedges on Pacifica, and distributes income back to LPs.
>
> Beyond that — structured products built on top of the options,
> and eventually, implied volatility as a tradeable asset.
>
> Perennia means perennial. The model doesn't expire. Neither does the ambition."

---

## Close (10 seconds)

*[Screen: App with live positions]*

> "Perennia. Perpetual options on Pacifica.
> The code is in the repo. The engine is running. Thank you."

---

---

## APPENDIX A — Technical Q&A Crib Sheet

> Save this for judge Q&A. Don't put it in the video.

### On the everlasting series
- From the Paradigm 2021 paper (Dave White et al.)
- 50-term geometric series, convergence error < 0.001%
- f = 1/8760 (one funding period = one hour as fraction of a year)
- Each term weighted by (1/2)^(n+1) — halved per period
- Key property: gamma is constant over calendar time — only changes with spot vs. strike

### On funding (theta replacement)
- funding = (mark_TWAP - intrinsic_payoff) / 24, per hour
- Longs pay, shorts receive
- Capped at +/- 4%/hr to match Pacifica's perp limits
- 720 TWAP samples per hour (one every 5 seconds)

### On the vol surface
- Zero external oracle dependency
- Base: 30-min EWMA halflife on Pacifica trade returns
- Skew: funding rate sign — positive funding = call premium
- Smile: call OI / put OI > 2.0 triggers 1.3x wing amplification
- Bounds: 10% floor, 300% cap on implied vol

### On hedge execution
- Delta threshold: 0.01 BTC before hedge fires (avoids over-trading)
- TWAP: rebalances > 1 BTC split into 5 slices over 5 x 5s cycles
- Signing: Solders (Rust/PyO3) Ed25519, payload keys sorted alphabetically, compact JSON
- Latency budget: ~350ms end-to-end (200ms Pacifica speedbump + ~150ms compute + network)

### On SPAN margin
- 12 scenarios: spot {-20%, -10%, 0%, +10%, +20%} x vol {-20%, 0%, +20%}
- Margin = max loss across all 12
- Defined-risk spreads: margin = max possible loss (bounded)
- Warning at 75%, close-only at 30%, liquidation at 15%

### On Privy wallets
- Master wallet: Privy MPC — private key never touches the server
- Agent wallet: server-controlled, policy allows signMessage only, cannot withdraw
- Builder code approval: stored per user in DB, appended to all Pacifica orders
- Auth: Privy-issued JWT verified via JWKS on every API request

### On the tech stack
- Backend: Python 3.11, FastAPI, SQLAlchemy 2.0 async, asyncpg, Uvicorn
- Databases: PostgreSQL (all state), Redis (TWAP samples — 720 per asset per hour)
- Signing: Solders (Rust via PyO3) — not pure Python
- Frontend: React 18, TypeScript, Vite, Privy SDK, Zustand, Recharts, Tailwind
- Deploy: Docker Compose — Hetzner CX22 (~5 euros/month) runs the full stack

### On the four engine loops
- QuoteEngine (5s): everlasting series for every strike, bid/ask, WebSocket broadcast
- HedgeEngine (5s): aggregate delta, fire Pacifica perp orders if deficit > threshold
- RiskEngine (5s): SPAN calculations, margin checks, liquidation evaluation
- FundingEngine (1h): 720 TWAP samples, hourly settlement, debit longs / credit shorts

---

## APPENDIX B — Timing Reference

| Section | Content | Target |
|---------|---------|--------|
| 1 | Problem & Idea — expiry fragmentation, gamma, oracles | 40s |
| 2 | Solution Overview — everlasting model, 4 engines, Pacifica | 40s |
| 3a | Login, wallet split, deposit | 30s |
| 3b | Options chain — skew, Greeks, vol surface | 35s |
| 3c | Placing a trade + watching hedge fire | 40s |
| 3d | Strategy builder — Iron Condor, payoff diagram | 35s |
| 3e | Funding & risk management | 30s |
| 4 | Pacifica integration — pricing, hedging, revenue | 50s |
| 5 | Value & Impact — 3 user types | 30s |
| 6 | What's Next — LP vaults, structured products, vol | 25s |
| — | Close | 10s |
| **Total** | | **~5m 45s** |

> Target under 6 minutes. Judges said shorter is better.
> The math, engine internals, and signing details are in the appendix for Q&A — not the video.
