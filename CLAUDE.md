# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Perennia is a perpetual (everlasting) options venue built on top of Pacifica DEX. The backend continuously prices options via the Paradigm everlasting series, manages inventory risk by delta-hedging on Pacifica perpetuals, and settles hourly funding to anchor mark price to intrinsic payoff. The frontend is a React + TypeScript trading UI.

## Common commands

Backend uses `uv` (Python 3.11) and a Makefile. Frontend uses `bun` with Vite.

```bash
make install      # uv sync --all-extras
make dev          # FastAPI on :8080 (uvicorn --reload)
make test         # pytest -v
make lint         # ruff check + mypy on core/
make fmt          # ruff format
make demo         # offline pricing/strategy demo (no keys)
make seed         # connect to Pacifica testnet, approve builder code

# single test
PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_everlasting.py -v
PYTHONPATH=. uv run --python 3.11 python -m pytest tests/test_black_scholes.py::test_name -v

# frontend
cd frontend && bun install
cd frontend && bun run dev      # Vite dev server :3000
cd frontend && bun run build    # tsc && vite build  (use as type-check)

# all-in-one (pricing + backend + frontend together)
bun run dev      # at repo root, via concurrently
```

`PYTHONPATH=.` is required for any Python entry point — the Makefile sets it; replicate it when invoking pytest/uvicorn directly.

## Architecture

### Layered dependency rule (do not violate)

```
core/      → (nothing — pure math, no I/O, no side effects)
exchange/  → (nothing)
db/        → (nothing)
engine/    → core/ + db/
api/       → engine/ + db/ + exchange/
frontend/  → api/  (HTTP + WS only)
```

`engine/` must never import from `api/`. `core/` must never import anything project-local. Circular imports are forbidden.

### Layer responsibilities

- `core/` — Black-Scholes, the everlasting geometric series (`everlasting.py`, 50-term, half-weighted), EWMA vol surface with skew + smile, SPAN-style margin (12 spot×vol scenarios), multi-leg strategy payoff/greeks. Stdlib + numpy/scipy only.
- `exchange/` — Pacifica adapter. `signer.py` implements canonical signing (recursive key sort, compact JSON, Ed25519, base58). `privy_signer.py` does the delegated-agent variant via Privy REST. `client.py` is the REST client; `websocket.py` consumes `trades.*` / `prices` channels. `builder.py` handles the `EVRLST` builder-code lifecycle.
- `engine/` — Async runtime loops driving the protocol:
  - `quote_engine.py` — prices the options chain on each tick.
  - `hedge_engine.py` — every ~5s, computes net portfolio delta from `options_book` and submits perp orders on Pacifica when |deficit| exceeds dynamic threshold.
  - `risk_engine.py` — every 5s, marks positions, records mark samples, evaluates margin tiers (50% warn / 30% close-only / 15% liquidate).
  - `order_engine.py` — every 5s, evaluates resting limit/stop/stop-limit orders.
  - `funding_engine.py` — every 1h, computes mark-TWAP funding and writes `FundingEvent` rows; capped at ±4%/hr.
  - `state.py` + `options_book.py` — shared in-memory protocol state.
- `api/` — FastAPI. `main.py` wires startup/shutdown for engines. `auth.py` verifies Privy ES256 JWTs with `PRIVY_JWT_VERIFICATION_KEY`. `routes/` holds all REST endpoints (`options`, `positions`, `funding`, `market`, `strategies`, `collateral`, `auth`, `invite`, `rpc`). `ws.py` broadcasts the `{spot, quotes, portfolio_greeks, hedge, funding_countdown, positions, orders}` snapshot on every engine tick. `lib/` has config, error envelope, rate limiter, serializers.
- `db/` — SQLAlchemy 2.0 async + Alembic. `models.py` defines all tables; `session.py` builds the engine; `helpers.py` has common queries.
- `pricing/` — separate Python service (`server.py`) used in dev (`bun run dev:pricing`); `deribit_vol.py` pulls reference vol.
- `frontend/` — React 18 + Vite + Tailwind + Zustand + Privy. Entry `App.tsx`, hooks under `src/hooks` (`useAuth`, `useWebSocket`, `useOptions`).

### Wallet model (master + agent)

Every Pacifica payload carries both `account` (the user's master Privy embedded Solana wallet) and `agent_wallet` (a server-controlled Privy server wallet, policy-restricted to `signMessage`). The agent signs; positions/PnL settle on master. The server never touches the master key. When adding any new Pacifica-bound action, route signing through the existing `exchange/signer.py` or `exchange/privy_signer.py` paths — do not introduce new signing code.

### Pacifica payload contract

Pacifica is strict: payloads must be flattened exactly as expected, keys recursively sorted, JSON encoded compactly (`separators=(',', ':')`), Ed25519-signed, signature base58-encoded. Some endpoints wrap responses as `{success, data}`, others return the payload directly — `client.py` handles both. Don't add ad-hoc payload construction outside `exchange/`.

### Reliability posture

Engine loops are isolated — one failed iteration must not stall the runtime. If the Pacifica market feed degrades, a bounded fallback simulator activates rather than halting pricing. Builder-code approval at startup is non-fatal. Preserve these properties when modifying engine or exchange code.

## Configuration

Env loaded via `pydantic-settings` (`api/lib/config.py`). Key vars: `PACIFICA_PRIVATE_KEY`, `PRIVY_APP_ID`, `PRIVY_APP_SECRET`, `PRIVY_JWT_VERIFICATION_KEY` (PEM), `DATABASE_URL` (use `localhost` locally, `postgres` inside Docker), `BUILDER_CODE` (`EVRLST`), `PACIFICA_API_URL`, `PACIFICA_WS_URL`, `CORS_ALLOWED_ORIGINS`, `RATE_LIMIT_MAX_REQUESTS`, `BODY_LIMIT_BYTES`. See `README.md` for the full table.

## Tooling notes

- Ruff: `target-version = py311`, `line-length = 100`, lints `E,F,I,W`, ignores `E501`.
- Mypy: `strict`, applied to `core/` only (tests/scripts excluded).
- Pytest: `asyncio_mode = "auto"`, tests under `tests/` (plus `tests/integration/`).
- Hatch wheel packages: `core, exchange, engine, api, db` (frontend and pricing are not part of the Python distribution).
