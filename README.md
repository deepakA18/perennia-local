# Perennia

**Institutional-grade everlasting options infrastructure built on Pacifica.**

Perennia is a full-stack perpetual options system that offers call and put exposure without expiry. The protocol continuously prices options using the Paradigm everlasting framework, manages inventory risk through automated delta hedging on Pacifica perpetual futures, and performs hourly funding settlement to anchor mark prices to intrinsic payoff.

Designed as production-grade infrastructure with explicit risk controls, wallet delegation, and exchange-native execution primitives.

## Executive Summary

- **Product:** non-expiring (everlasting) options venue with strategy support.
- **Venue integration:** Pacifica powers market data, account surfaces, and perp hedging execution.
- **Risk design:** SPAN-like margin, 5-second hedge/risk loops, hourly funding settlement.
- **Wallet architecture:** Privy-backed master/agent model for delegated execution without exposing user master keys.

---

## How It Works

### Everlasting Option Pricing

An everlasting option is a geometric series over Black-Scholes prices at fractional time horizons:

$$V = \sum_{n=0}^{N} \left(\frac{1}{2}\right)^{n+1} \cdot V_{\text{BS}}\!\left(S,\, K,\, \sigma,\, r,\, T = n \cdot f\right)$$

where $f = \tfrac{1}{8760}$ (one-hour funding period) and $N = 50$ terms. The weight at $n = 50$ is $\approx 4.4 \times 10^{-16}$, making the series numerically exact.

### Greeks

Greeks are weighted sums of their Black-Scholes equivalents at each tenor:

$$\Delta = \sum_{n=0}^{N} \left(\tfrac{1}{2}\right)^{n+1} \Delta_{\text{BS}}(T\!=\!nf) \qquad \Gamma = \sum_{n=0}^{N} \left(\tfrac{1}{2}\right)^{n+1} \Gamma_{\text{BS}}(T\!=\!nf)$$

Key property: **Γ is constant over calendar time.** Because there is no expiry, gamma does not accelerate toward expiry — it is purely a function of spot vs. strike. This eliminates pin risk.

### Hourly Funding

Every hour, the protocol settles a funding payment that ties the perpetual mark price back to its intrinsic payoff:

$$\text{funding} = \frac{\overline{\text{mark}} - \text{payoff}(S)}{24} \quad \text{per hour}$$

$$\text{payoff}_{\text{call}} = \max(S - K,\; 0) \qquad \text{payoff}_{\text{put}} = \max(K - S,\; 0)$$

Longs pay, shorts receive. Capped at ±4 %/hr.

### Vol Surface

The implied vol surface is oracle-free, built from real trading activity on Pacifica:

$$\sigma(K) = \underbrace{\sigma_{\text{base}}}_{\text{30-min EWMA}} + \underbrace{\alpha_s \cdot r_f \cdot \ln\!\tfrac{K}{S}}_{\text{skew}} + \underbrace{\alpha_m \cdot \ln^2\!\tfrac{K}{S} \cdot \left(1 + \rho \cdot \ln\!\tfrac{K}{S}\right)}_{\text{OI smile}}$$

### Margin

SPAN-style: 12 scenarios across spot shocks $\lbrace -20\%,\, -10\%,\, +10\%,\, +20\% \rbrace$ × vol shocks $\lbrace 0.8\sigma,\, 1.0\sigma,\, 1.2\sigma \rbrace$. Required margin = worst-case scenario PnL. Defined-risk spreads use `max_loss` instead of the naked scenario result.

### Gamma Scalping Break-Even

$$\text{break-even:} \quad \sigma_{\text{realized}} = \sigma_{\text{implied}}$$

$$\text{gamma PnL/hr} = \tfrac{1}{2} \cdot \Gamma \cdot \sigma_r^2 \cdot S^2 \cdot \Delta t \qquad \text{funding cost/hr} = \frac{\overline{\text{mark}} - \text{payoff}}{24}$$

---

## Architecture

```mermaid
flowchart LR
    USER(["User"])

    subgraph FE["Frontend — React + TypeScript"]
        FN["Options Chain  ·  Orders  ·  Strategy Builder\nuseAuth  ·  useWebSocket  ·  useOptions"]
    end

    subgraph API["API — FastAPI"]
        AP["REST /api/*  ·  WebSocket /ws\nJWT auth  ·  Rate limiter"]
    end

    subgraph ENG["Engine — Python Async"]
        EN["QuoteEngine  ·  HedgeEngine ×5s\nFundingEngine ×1h  ·  RiskEngine  ·  OptionsBook"]
    end

    subgraph MATH["Core Math"]
        MA["Everlasting Options  ·  Black-Scholes Δ Γ Θ V\nVol Surface EWMA  ·  SPAN Margin"]
    end

    subgraph EXCH["Exchange Adapter"]
        EX["Ed25519 Signer  ·  REST Client \nMarket WS Feed"]
    end

    PG[("PostgreSQL")]
    RD[("Redis")]
    PRIVY(["Privy"])
    PAC(["Pacifica DEX\nPerp Futures · Spot Feed"])
    SOL(["Solana RPC"])

    USER  -->                               FE
    FE   <-->|"REST + WS"                  | API
    API   -->|"verify JWT"                 | PRIVY
    API   -->                               ENG
    ENG   -->                               MATH
    ENG   -->                               EXCH
    ENG   -->                               PG
    ENG   -->                               RD
    EXCH  -->|"delta-hedge perp orders"    | PAC
    PAC   -->|"spot prices "               | EXCH
    PRIVY -->|"agent wallet key"           | EXCH
    FE    -->|"USDC deposit"              | SOL

    classDef fe   fill:#1e3a5f,stroke:#4a9eff,color:#d0e8ff
    classDef api  fill:#1a3a1a,stroke:#4caf50,color:#d0f0d0
    classDef eng  fill:#3a2a10,stroke:#ff9800,color:#fde8c0
    classDef math fill:#2a1a3a,stroke:#9c27b0,color:#ead0f0
    classDef exc  fill:#0d2a30,stroke:#00bcd4,color:#c0eef5
    classDef db   fill:#2a1a1a,stroke:#ef5350,color:#f5d0d0
    classDef ext  fill:#222236,stroke:#90a4ae,color:#dde4ee

    class FE,FN fe
    class API,AP api
    class ENG,EN eng
    class MATH,MA math
    class EXCH,EX exc
    class PG,RD db
    class PRIVY,PAC,SOL ext
```

### Repository Layout

```
core/        Pure math — BS pricing, everlasting series, vol surface, margin, strategies
exchange/    Pacifica adapter — Ed25519 signer, REST client, WebSocket feed, builder code
engine/      Protocol brain — quote, hedge, funding, risk engines + options book
api/         FastAPI backend — REST routes, WebSocket streaming, auth, rate limiting
frontend/    React + TypeScript — options chain, greeks, payoff charts, strategy builder
db/          SQLAlchemy 2.0 models + Alembic migrations
scripts/     Testnet seeding, demo scenarios
tests/       Pytest suite — BS validation, everlasting convergence, strategy payoffs
docs/        Architecture, protocol deep dive, skill references
```

### Dependency Rule

```
core/     →  (nothing)
exchange/ →  (nothing)
db/       →  (nothing)
engine/   →  core/  +  db/
api/      →  engine/  +  db/  +  exchange/
frontend/ →  api/  (HTTP + WS only)
```

Circular imports are forbidden. `engine/` never imports from `api/`. `core/` has no side effects.

---

## Rust math kernel (optional)

Perennia ships a Rust kernel (`perennia_math`) that implements Black-Scholes,
everlasting pricing, SPAN margin, and liquidation calculations. It's a drop-in
replacement for `core/black_scholes.py`, `core/everlasting.py`, `core/margin.py`
gated by an env var.

**Build:**

    maturin develop --release -m perennia_math/Cargo.toml

**Enable:**

    PERENNIA_USE_RUST_MATH=1 uvicorn api.main:app

**Verify:**

    curl http://localhost:8000/health | jq .kernel    # → "rust"

See [docs/rust-kernel-rollout.md](docs/rust-kernel-rollout.md) for the
staged rollout procedure.

---

## Pacifica Integration (Detailed)

Pacifica is deeply embedded in Perennia’s runtime and is not treated as a thin order-routing plugin.

### 1) Market Data (Pacifica WS + REST)

- Perennia subscribes to Pacifica market channels (`trades.*`, `prices`) for near-real-time spot updates.
- Data is normalized into internal spot state and consumed by Quote, Hedge, Funding, and Risk engines.
- If Pacifica feed freshness degrades, Perennia activates a bounded fallback simulator to avoid hard protocol stalls.

### 2) Execution Plane (Perp Hedges)

- The options book’s net delta is hedged on Pacifica perpetuals every ~5 seconds.
- Hedge size is thresholded by static + USD notional constraints and tightened dynamically under high gamma.
- Orders are submitted through the Pacifica client with fill verification and persisted hedge audit records.

### 3) Signing and Canonical Payload Compliance

- Perennia implements Pacifica’s canonical signing flow: recursive key sorting, compact JSON encoding, Ed25519 signing, base58 signature transport.
- Payload fields are flattened exactly as expected by Pacifica API endpoints.
- Both direct mode (protocol signer) and delegated mode (agent wallet signing for master account) are supported.

### 4) Delegated Wallet Model (Master + Agent)

- `account` identifies the user/master settlement account on Pacifica.
- `agent_wallet` identifies the delegated signer used for execution.
- This enables server-side automation (hedging, operational actions) while keeping master-key custody with the user.

### 5) Builder Code Lifecycle

- Builder code is injected into trading payloads for attribution and fee semantics.
- On startup, Perennia attempts protocol-level builder approval and fee-recipient registration (non-fatal if unavailable).
- User-level builder flows are also supported via Privy-backed delegated signing paths.

### 6) Account, Position, and Drift Reconciliation

- Perennia reads Pacifica account and position surfaces to reconcile local hedge state against venue truth.
- This protects against state drift after partial fills, transient network failures, or restart boundaries.

### 7) Collateral + Wallet Coupling

- Perennia’s collateral routes (deposit/verify/withdraw) are Solana-native, but operationally tied to the same wallet mappings used for Pacifica execution.
- Deposit and withdrawal paths preserve a clear separation between user-owned master identity and delegated operational wallet.

### 8) Reliability Controls Around Pacifica Dependency

- Retry logic on transient REST failures.
- Wrapped response compatibility handling (`{ success, data }` vs direct payloads).
- Graceful degradation for optional startup operations.
- Continuous loop isolation so one failed action does not halt the full protocol runtime.

---

## Runtime Loops

| Loop | Cadence | Responsibility |
|------|---------|----------------|
| **HedgeEngine** | 5 s | Aggregate net delta across all open positions → submit perp order to Pacifica if `\|deficit\|` exceeds dynamic threshold |
| **RiskEngine** | 5 s | Reprice all positions, record mark samples, check margin ratios, trigger close-only or liquidation |
| **OrderEngine** | 5 s | Evaluate resting limit / stop / stop-limit orders; fill from QuoteEngine on trigger |
| **FundingEngine** | 1 h | Compute mark TWAP over the past hour, calculate funding rate, debit longs / credit shorts, record `FundingEvent` |

---

## API Reference

### Options Orders

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/option/order` | Submit a new options order |
| `GET` | `/api/option/orders` | List open orders for the authenticated user |
| `DELETE` | `/api/option/order/{id}` | Cancel a resting order |

**Request body — `POST /api/option/order`**

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `user` | string | Yes | Solana wallet address |
| `asset` | string | Yes | `BTC` · `ETH` · `SOL` · `HYPE` |
| `strike` | number | Yes | Strike price in USD |
| `option_type` | string | Yes | `call` or `put` |
| `is_long` | boolean | Yes | `true` = buy, `false` = sell |
| `size` | number | Yes | Contract size |
| `order_type` | string | Yes | `market` · `limit` · `stop` · `stop_limit` |
| `duration` | string | Yes | `EV` · `1D` · `7D` · `30D` |
| `limit_price` | number | Conditional | Required for `limit` and `stop_limit` |
| `stop_price` | number | Conditional | Required for `stop` and `stop_limit` |

**Error envelope**

```json
{
  "code": "invalid_request | stale_market_data | trading_halted | insufficient_margin | ...",
  "message": "Human-readable description"
}
```

### Other Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/positions` | Open positions for the authenticated user |
| `DELETE` | `/api/position/{id}` | Close a position at market |
| `GET` | `/api/funding/rates` | Current funding rates + time to next settlement |
| `GET` | `/api/funding/history` | Historical funding events for a position |
| `GET` | `/api/market/chain` | Full options chain with quotes, greeks, and margin |
| `GET` | `/api/market/spot` | Current spot prices for all supported assets |
| `POST` | `/api/strategies/analyze` | Multi-leg payoff analysis (greeks, max loss, breakevens) |
| `GET/POST` | `/api/collateral` | Collateral balance, deposit, withdraw |
| `GET` | `/health` | Liveness probe |
| `GET` | `/ready` | Readiness probe — checks Postgres, Redis, pricing |

**WebSocket — `ws://host/ws`**

Broadcasts on every engine tick:

```jsonc
{
  "type": "update",
  "timestamp": 1713000000,
  "spot": { "BTC": 68420.5, "ETH": 3210.0 },
  "quotes": [ /* options chain with bid/ask/greeks */ ],
  "portfolio_greeks": { "delta": 0.42, "gamma": 0.003, "theta": -12.4, "vega": 85.0 },
  "hedge": { "status": "hedged", "deficit": 0.001 },
  "funding_countdown": 1847,
  "positions": [ /* open positions */ ],
  "orders": [ /* resting orders */ ]
}
```

---

## Local Setup

### Prerequisites

- Python 3.11+
- Node.js 18+
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) — Python package manager
- PostgreSQL + Redis

### 1. Install dependencies

```bash
git clone <repo-url> && cd perennia
uv sync --all-extras          # creates .venv, installs runtime + dev deps
cd frontend && npm install && cd ..
```

### 2. Configure environment

```bash
cp .env.example .env
```

| Variable | Required | Description |
|----------|----------|-------------|
| `PACIFICA_PRIVATE_KEY` | Live trading | Base58-encoded Ed25519 private key for the agent wallet |
| `PRIVY_APP_ID` | Wallet integration | Privy application ID |
| `PRIVY_APP_SECRET` | Wallet integration | Privy application secret |
| `PRIVY_JWT_VERIFICATION_KEY` | Auth | PEM key for verifying Privy access tokens on the backend |
| `DATABASE_URL` | Yes | External Postgres (Azure Flexible Server). Include `?sslmode=require` and URL-encode any special chars in the password |
| `REDIS_URL` | Yes | External Redis. Format: `redis://:<password>@<host>:6379/0` |
| `BUILDER_CODE` | Pre-filled | `EVRLST` — protocol builder code on Pacifica |
| `PACIFICA_API_URL` | Pre-filled | Testnet REST endpoint |
| `PACIFICA_WS_URL` | Pre-filled | Testnet WebSocket endpoint |
| `CORS_ALLOWED_ORIGINS` | Production | Comma-separated browser origin allowlist |
| `RATE_LIMIT_MAX_REQUESTS` | Production | Fixed-window request ceiling per IP per method |
| `BODY_LIMIT_BYTES` | Optional | Maximum accepted request body size |

### 3. Verify

```bash
make test                    # pytest suite
cd frontend && npm run build  # TypeScript + Vite build check
make demo                    # offline pricing demo — no keys required
```

---

## Running

### Local (hot reload)

```bash
make dev                     # FastAPI backend on :8080
cd frontend && npm run dev   # Vite dev server on :3000
```

### Available Commands

| Command | Description |
|---------|-------------|
| `make dev` | Start backend with hot reload |
| `make demo` | Offline demo — pricing, greeks, multi-leg strategies |
| `make seed` | Seed Pacifica testnet — connect, check account, approve builder code |
| `make test` | Run pytest suite |
| `make lint` | `ruff check` + `mypy` |
| `make fmt` | Auto-format with `ruff` |

---

## Privy Integration

Perennia uses Privy for both user authentication and wallet infrastructure, following the **master / agent wallet split** pattern (inspired by PulsarX on Hyperliquid).

### Wallet Architecture

```
┌──────────────────────────────────────────────────────────┐
│  MASTER WALLET  (Privy embedded, user-owned, Solana)     │
│  • Created on first login (email / social / web3)        │
│  • User retains full custody — server never holds key    │
│  • Used for: USDC deposits, withdrawals,                 │
│              builder code approval (one-time)            │
├──────────────────────────────────────────────────────────┤
│  AGENT WALLET  (Privy server wallet, server-controlled)  │
│  • Created by backend via @privy-io/node SDK             │
│  • Registered as Pacifica agent_wallet for the master    │
│  • Used for: signing delta-hedge perp orders only        │
│  • Policy-restricted: cannot transfer or withdraw        │
└──────────────────────────────────────────────────────────┘
```

### How Delegation Works on Pacifica

Every signed request to Pacifica carries both wallet identities:

```json
{
  "account":      "MASTER_WALLET_PUBKEY",
  "agent_wallet": "AGENT_WALLET_PUBKEY",
  "signature":    "...(Ed25519, signed by agent wallet)..."
}
```

The **agent signs** but all positions, margin, and PnL settle against the **master's account**. The user never loses custody. The server never touches the master key.

### Per-User Onboarding Flow

```
1. User logs in via Privy (email / social / existing wallet)
   └─ Privy creates embedded Solana wallet  →  MASTER wallet

2. Backend calls Privy Node SDK to create a server wallet
   └─ Privy returns agent wallet ID + pubkey  →  AGENT wallet

3. Backend stores:  privy_user_id → master_pubkey + agent_wallet_id
   (UserWalletMapping table in PostgreSQL)

4. User approves builder code EVRLST from master wallet (one-time)
   └─ POST /account/builder_codes/approve, signed by master

5. All subsequent delta hedges:
   └─ HedgeEngine calls Privy to sign payload with agent wallet
   └─ Order submitted to Pacifica with account=master, agent=agent
```

### Frontend Setup

```typescript
// App.tsx
<PrivyProvider
  appId={process.env.PRIVY_APP_ID}
  config={{
    loginMethods: ['email', 'wallet', 'google'],
    embeddedWallets: {
      createOnLogin: 'users-without-wallets',
      chains: ['solana'],
    },
  }}
>
  <App />
</PrivyProvider>

// useAuth.ts
const { login, authenticated, user } = usePrivy();
// user.wallet.address  →  master wallet pubkey
// stored as Bearer JWT on every API request
```

### Backend Agent Signing

```python
# exchange/signer.py  —  signs Pacifica hedge orders via Privy
payload = build_pacifica_payload(order, master_pubkey, agent_pubkey)
compact  = json.dumps(sort_keys_recursive(payload), separators=(',', ':'))

# Privy Node SDK call (via httpx to Privy REST)
response = privy_client.sign_message(
    wallet_id=agent_wallet_id,
    message=compact.encode(),
)
signature_b58 = base58.b58encode(response.signature).decode()
```

### SDK Packages

| Package | Where used | Purpose |
|---------|-----------|---------|
| `@privy-io/react-auth` | Frontend | Auth, embedded wallet creation, JWT |
| `@privy-io/node` | Backend (Node layer) | Create agent wallets, sign messages |
| Privy REST API | Backend (Python) | `httpx` calls for agent wallet signing |

### Security Properties

- The master wallet private key is **never sent to the server**. Privy holds it in a distributed MPC system accessible only to the user.
- The agent wallet is server-controlled but **policy-restricted** to `signMessage` only — it cannot initiate transfers, withdrawals, or any on-chain transaction outside Pacifica order signing.
- JWT verification uses ES256 with Privy's PEM public key (`PRIVY_JWT_VERIFICATION_KEY`) — validated on every authenticated API request.

---

## Margin & Risk

| Threshold | Ratio | Action |
|-----------|-------|--------|
| Maintenance margin | 50 % of initial | Warning |
| Close-only | 30 % | No new positions allowed |
| Liquidation | 15 % | Partial or full liquidation |

**Circuit breakers**

- Max portfolio delta: 10 BTC equivalent — new orders rejected if exceeded
- Max total open interest: 100 BTC equivalent
- Vol spike: 3× baseline IV → new orders halted for 5 minutes

---

## Multi-Leg Strategies

The strategy builder supports:

| Strategy | Legs |
|----------|------|
| Straddle | Long call + long put, same strike |
| Strangle | Long OTM call + long OTM put |
| Bull call spread | Long lower call + short upper call |
| Bear put spread | Long upper put + short lower put |
| Iron condor | Short strangle + long wider strangle |
| Butterfly | Long lower call + 2× short ATM call + long upper call |

Each strategy analysis returns: net greeks, payoff curve, max loss, max profit, breakeven prices, and required margin.

---

## References

- [Paradigm — Everlasting Options](https://www.paradigm.xyz/2021/05/everlasting-options)
- [Paradigm — Power Perpetuals](https://www.paradigm.xyz/2021/08/power-perpetuals)
- [Panoptic Whitepaper](https://arxiv.org/html/2204.14232)
- [Block Scholes × Panoptic](https://www.blockscholes.com/research/block-scholes-x-panoptic-perpetual-option)
- [Pacifica API Docs](https://pacifica.gitbook.io/docs/api-documentation/api)