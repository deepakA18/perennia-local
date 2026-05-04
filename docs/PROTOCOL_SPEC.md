# Perennia — Protocol Math, Mechanisms, and Defaults

A single-document specification suitable for external review (e.g., Supergrok). Covers everything that prices, hedges, margins, settles, or halts on the Perennia options protocol on Pacifica.

Current status: testnet (Pacifica testnet API). Builder code program inactive on testnet; orders submitted without `builder_code` field.

---

## 1. Underlying primitive: Black-Scholes (European)

All option pricing is built on the Black-Scholes model evaluated at multiple times-to-expiry; we never actually trade European options — they are the building block for the everlasting series in §2.

**d₁, d₂:**
$$
d_1 = \frac{\ln(S/K) + (r + \tfrac{1}{2}\sigma^2)\,T}{\sigma\sqrt{T}}, \qquad d_2 = d_1 - \sigma\sqrt{T}
$$

**Price:**
$$
\text{Call} = S\,N(d_1) - K\,e^{-rT}\,N(d_2)
$$
$$
\text{Put}  = K\,e^{-rT}\,N(-d_2) - S\,N(-d_1)
$$

Where `N(·)` is the standard normal CDF (computed via `erf` to avoid scipy dependency).

**Greeks (call/put differences noted):**
- **Δ** (delta): `N(d₁)` for call, `N(d₁) − 1` for put.
- **Γ** (gamma): `φ(d₁) / (S·σ·√T)`, identical for call/put.
- **Θ** (theta): per-year value `−(S·φ(d₁)·σ)/(2√T) ∓ r·K·e^{-rT}·N(±d₂)`, **then divided by 8760** to express as per-hour decay.
- **ν** (vega): `S·φ(d₁)·√T · 0.01`, returned per 1 % vol change (not per unit).
- **ρ** (rho): `±K·T·e^{-rT}·N(±d₂) · 0.01`, per 1 % rate change.

Where `φ(·)` is the normal PDF.

**Numerical guards (after H2 fix):**
- `MIN_SIGMA = 1e-6`, `MIN_T = 1e-12`.
- `S ≤ 0` or `K ≤ 0` → return `0.0` for price and zero Greeks. Caller responsibility.
- `T < MIN_T` → return intrinsic.
- `σ < MIN_SIGMA` → return deterministic-payoff value `max(S − K·e^{-rT}, 0)` (call) / `max(K·e^{-rT} − S, 0)` (put). No BS path.

**Implied vol inversion (`implied_vol`):**
- Newton-Raphson with Vega step. Initial guess σ = 0.5.
- Falls back to bisection on `[1e-4, 20.0]` (was `[0.001, 10.0]` before H3) if Newton diverges or vega is too small.
- Bisection runs up to 200 iterations, returns `None` if final residual exceeds `100 × tol` (no silent boundary return).
- Pre-checks: returns `None` if price is below intrinsic or above the no-arb upper bound (S for call, K·exp(-rT) for put).

---

## 2. Everlasting Options (Paradigm formula)

The instrument the protocol actually trades. Continuously settled via funding, no expiry.

**Fair value (price):**
$$
P_\infty(S, K, \sigma, r, f) = \sum_{n=1}^{N} \left(\tfrac{1}{2}\right)^n \cdot \mathrm{BS}(S, K, T = n\cdot f, \sigma, r)
$$

Where:
- `f` = funding period in years (`1/8760` ≈ `0.0001142` for hourly funding on Pacifica).
- `N` = 50 (truncation; weight at n = 50 is `2^{-50} ≈ 8.9e-16`, well below float precision).

**Greeks:** same formula with `bs_greeks` substituted for `bs_price`. Each Greek is a weighted sum with weights `(1/2)^n`.

**Critical correctness note (bug #1 fix):** the loop iterates `n = 1..N` (not `0..N-1`). Earlier code used `T = n·f` with `n` starting at 0 → first weight (½) landed on `BS(T=0) = intrinsic` → every price and Greek was systematically halved. Verified against an independent reference implementation in `core/everlasting_reference.py` over a 4×5×4×3×2 = 480-case parametric grid to within `1e-10` relative tolerance.

**Equivalent DTE (display heuristic):**
$$
\mathrm{equivalent\_dte} = 2f \cdot 365.0
$$
Derivation: `E[T] = Σ_{n=1}^∞ n·(½)^n·f = 2f`. For hourly funding (`f = 1/8760`), DTE ≈ 0.083 days ≈ 2 hours.

**Funding rate (per hour, per contract):**
$$
\mathrm{rate} = \mathrm{clip}\!\left(\frac{\mathrm{mark} - \mathrm{intrinsic}}{24},\ \pm\,c\cdot K\right)
$$

Where:
- `mark` = TWAP of the option's mark price over the prior hour.
- `intrinsic` = `max(S - K, 0)` (call) / `max(K - S, 0)` (put).
- `24` = `FUNDING_PERIODS_PER_DAY` (hourly settlement).
- `c` = cap in fraction of strike per hour. **Default `c = 50 bps = 0.005`**, configurable via `MAX_FUNDING_RATE_BPS_PER_HOUR`.

Sign convention: positive rate → longs pay shorts (normal regime, `mark > intrinsic`).

**Funding payment per position per settlement:**
$$
\mathrm{payment} = \mathrm{sign} \cdot \mathrm{rate} \cdot |\mathrm{size}|, \quad \mathrm{sign} = \begin{cases} +1 & \text{long} \\ -1 & \text{short} \end{cases}
$$

Accumulated on the position; settled to `cash_balance` only at close (see §5).

---

## 3. Volatility Surface

### 3.1 EWMA realized volatility (internal source)

Time-weighted EWMA of squared log returns, annualised.

For each new mark observation at time `t`:
$$
\Delta t_{\text{years}} = \frac{t - t_{\text{prev}}}{365.25 \cdot 86400}
$$
$$
\mathrm{instant\_var} = \min\!\left(\frac{(\ln(p / p_{\text{prev}}))^2}{\Delta t_{\text{years}}},\ V_{\max}\right)
$$
$$
\mathrm{decay} = \lambda^{\Delta t}, \quad \lambda = e^{-\ln 2 / \tau_{1/2}}
$$
$$
\mathrm{var}_t = \mathrm{decay} \cdot \mathrm{var}_{t-1} + (1 - \mathrm{decay}) \cdot \mathrm{instant\_var}
$$
$$
\sigma_{\mathrm{EWMA}} = \sqrt{\mathrm{var}_t}
$$

**Defaults:**
- `halflife_seconds (τ_{1/2}) = 3600` (1 hour).
- `min_samples = 10` (returns seed σ until warm).
- `min_dt_seconds = 5.0` (skip ticks closer than 5s; do **not** advance `t_prev` on skip — next accepted tick captures full return).
- `max_instant_var = 4.0` (cap: single tick can't imply > 200 % annualised vol).
- `seed_variance = 0.1225` (= `0.35²`, typical BTC realized).

### 3.2 Internal IV (per strike)

$$
\sigma_{\mathrm{int}}(K, S) = \mathrm{clip}(\,\mathrm{base} + \mathrm{skew} + \mathrm{smile},\ 0.10,\ 1.5\,)
$$

$$
\mathrm{base} = \max(\,\sigma_{\text{floor}},\ \sigma_{\mathrm{EWMA}} \cdot (1 + \pi_{\text{vol}})\,)
$$

$$
\mathrm{skew} = \beta_{\text{struct}} \cdot m + \beta_{\text{fund}} \cdot r_{\text{funding}} \cdot m, \quad m = \ln(K/S)
$$

$$
\mathrm{smile} = \beta_{\text{smile}} \cdot m^2 \cdot \left(1 + 0.3 \cdot \mathrm{oi\_ratio} \cdot m\right), \quad \mathrm{oi\_ratio} = \frac{\mathrm{call\_OI} - \mathrm{put\_OI}}{\mathrm{call\_OI} + \mathrm{put\_OI}}
$$

**Defaults:**
- `vol_risk_premium (π_vol) = 0.08`.
- `vol_floor = 0.40`.
- `structural_skew (β_struct) = -0.50` (OTM puts carry crash premium in crypto).
- `skew_sensitivity (β_fund) = 0.5` (added on top of structural).
- `smile_sensitivity (β_smile) = 4.0`.

### 3.3 External IV (Deribit, secondary source)

- ATM IV + per-strike surface fetched from Deribit every ~30s.
- Linearly interpolated between adjacent strike points; flat extrapolation outside the surface range.
- Stale after 120s — falls back to internal-only.

### 3.4 Mark IV blend (winsorize, after bug #4 fix)

When external is fresh:
$$
\mathrm{ext\_clamped} = \mathrm{clip}\!\left(\sigma_{\mathrm{ext}},\ \frac{\sigma_{\mathrm{int}}}{k},\ \sigma_{\mathrm{int}} \cdot k\right)
$$
$$
\mathrm{Mark\ IV} = \mathrm{clip}\!\left(\,0.5\,\sigma_{\mathrm{int}} + 0.5\,\mathrm{ext\_clamped},\ 0.10,\ 1.5\,\right)
$$

**Default `k = 2.0`** (configurable via `VOL_SOURCE_MAX_RATIO`, clamped to `[1, 10]`).

**Worst-case bound:** for any external value, `Mark IV ∈ [internal·(1+1/k)/2, internal·(1+k)/2]`. With k=2: `[0.75·internal, 1.5·internal]`.

**Replaced** an earlier "median" of `(internal, external, mid)` where `mid = (internal+external)/2`. That median always equals the mean of the two values, so it provided **zero outlier rejection** despite the docstring claim.

**Mainnet completion path (deferred):** add a real third independent vol source (Binance/OKX, or Pacifica's option order book IV) and use a true `median(A, B, C)` for genuine outlier rejection.

---

## 4. Margin Engine (SPAN scenarios)

### 4.1 Single-position margin

**Long option:** `initial_margin = 0` (after bug #2 fix; the premium is already paid, so max additional loss from this position is 0). For backwards compatibility / capital-tied tracking, `margin_locked = current_mark × size` — represents capital-locked-behind-the-position, not risk margin.

**Short option:** SPAN-style worst-case scenario analysis.

For each `(spot_shock, vol_shock)` pair:
$$
S' = S \cdot (1 + \mathrm{spot\_shock}), \quad \sigma' = \sigma \cdot \mathrm{vol\_shock}
$$
$$
\mathrm{loss}(S', \sigma') = (\mathrm{everlasting\_price}(S', K, \sigma') - \mathrm{entry\_price}) \cdot |\mathrm{size}|
$$

Take the maximum loss across the scenario grid:
$$
\mathrm{worst\_loss} = \max\,\{\mathrm{loss}(S', \sigma')\,:\,(\mathrm{spot\_shock}, \mathrm{vol\_shock}) \in \mathrm{grid}\}
$$

Apply strike-aware floor:
$$
\mathrm{initial\_margin} = \max\!\left(\mathrm{worst\_loss},\ 0.05 \cdot |\mathrm{size}| \cdot \max(S, K)\right)
$$

**Scenario grid (after bug #5 fix):**
- `SPOT_SHOCKS = [-0.50, -0.30, -0.20, -0.10, 0.0, 0.10, 0.20, 0.30, 0.50]` (was `±0.20` only)
- `VOL_SHOCKS = [0.8, 1.0, 1.2]`
- `9 × 3 = 27` scenarios per position.

**Maintenance margin:** `0.75 × initial_margin`.

### 4.2 Spread margin (multi-leg)

Sample portfolio P&L over a strike-aware spot grid (after bug H7 fix):
- All leg strikes (kink points).
- `±5%` of each leg strike (local gamma curvature).
- `S × (1 + x · 0.01)` for `x ∈ [-50, 50]` (wide ±50% grid, 1% steps).

Plus the same SPAN `(spot_shock, vol_shock)` grid as §4.1.

Margin = max loss over all sampled spot/vol points, with floor:
$$
\mathrm{margin} = \max\!\left(\mathrm{max\_loss},\ \mathrm{premium\_floor}\right)
$$
$$
\mathrm{premium\_floor} = \sum_{\mathrm{long\,legs}} P_\infty(S, K_\ell, \sigma) \cdot |\mathrm{size}_\ell|
$$

**Defined-risk detector (`_is_defined_risk`):**
- All long → defined.
- Otherwise: within each option type (call/put), `total_long_size ≥ total_short_size` ⇒ defined.

---

## 5. Cash-Flow Contract & Equity (after bug #2 fix)

### 5.1 On open

| | Long | Short |
| --- | --- | --- |
| `cash_delta` | `−entry_mark · size` | `+entry_mark · size` |
| `margin_locked` (stored) | `current_mark · size` (≡ entry × size at the open instant) | `SPAN_initial` |
| Pre-open check | `withdrawable ≥ entry · size` | `withdrawable ≥ SPAN_initial` |

### 5.2 On close (full or partial)

$$
\mathrm{cash\_delta} = \mathrm{sign} \cdot \mathrm{exit\_mark} \cdot |\mathrm{size\_to\_close}| - \mathrm{funding\_share}
$$

$$
\mathrm{realized\_pnl\_recorded} = \mathrm{sign} \cdot (\mathrm{exit\_mark} - \mathrm{entry\_mark}) \cdot |\mathrm{size\_to\_close}| - \mathrm{funding\_share}
$$

`cash_delta` is what hits `cash_balance`. `realized_pnl_recorded` is the trader-visible P&L written to the position record / events / UI.

### 5.3 Equity formula

$$
\mathrm{equity}(u) = \mathrm{cash}(u) + \sum_{\mathrm{open\,pos}} \mathrm{sign}_\ell \cdot \mathrm{mark}_\ell \cdot \mathrm{size}_\ell - \sum_{\mathrm{open\,pos}} \mathrm{accumulated\_funding}_\ell
$$

### 5.4 Withdrawable

$$
\mathrm{withdrawable}(u) = \max(\,0,\ \mathrm{equity}(u) - \mathrm{margin\_locked\_total}(u) - \mathrm{order\_margin\_reserved}(u)\,)
$$

For an all-long account this collapses to `cash − funding − order_margin` (the long-position value contributes equally to equity and to margin_locked, cancelling out).

### 5.5 Two invariants the contract must satisfy

**(A) Lifetime cash conservation:**
$$
\Delta\mathrm{cash}_{\mathrm{open}} + \Delta\mathrm{cash}_{\mathrm{close}} = \mathrm{sign} \cdot (\mathrm{exit} - \mathrm{entry}) \cdot |\mathrm{size}| - \mathrm{accumulated\_funding}
$$

**(B) Open is wealth-neutral:** `equity_after_open == equity_before_open`. Verified:
$$
\Delta\mathrm{equity} = \Delta\mathrm{cash} + \Delta(\mathrm{sign} \cdot \mathrm{mark} \cdot \mathrm{size}) = -\mathrm{sign}\cdot \mathrm{entry}\cdot \mathrm{size} + \mathrm{sign}\cdot \mathrm{entry}\cdot \mathrm{size} = 0
$$

Both invariants are pinned by `tests/test_accounting.py` over 144 parametric scenarios.

### 5.6 Counterparty (deferred, mainnet completion)

The protocol's option book is currently an **implicit counterparty** — `apply_realized_pnl` creates/destroys cash without an offsetting ledger entry. A real "counterparty ledger" / insurance-fund accounting is a separate spec for mainnet.

---

## 6. Risk Engine

### 6.1 Margin states (per account)

| State | Trigger condition |
| --- | --- |
| `NORMAL` | `equity ≥ initial_margin_required` |
| `CLOSE_ONLY` | `equity < initial_margin_required` (and not in liquidation) — new opens blocked |
| `PARTIAL_LIQUIDATION` | `equity < maintenance_margin_required` |
| `FULL_LIQUIDATION_PENDING` | `equity < liquidation_threshold` |
| `LIQUIDATED` | terminal |

Defaults:
- `maintenance_margin_ratio = 0.50` → `maintenance = 0.50 × initial`.
- `liquidation_margin_ratio = 0.15` → `liquidation = 0.15 × initial`.
- `partial_restore_buffer = 1.05`.

State transitions are version-checked under optimistic concurrency (after H5 fix) to prevent races between order placement and risk-state update.

### 6.2 Capacity limits (after H6 fix — pre-emptive blocking)

Before opening any new position, `check_capacity_for_new_position` rejects on:
- `Σ |size_open| + |new_size| > max_total_oi` → `oi_breach`.
- `|net_delta_after_new| > max_portfolio_delta` → `delta_breach`.

Defaults:
- `max_total_oi = 100.0`.
- `max_portfolio_delta = 10.0`.
- `max_size_per_position = 10.0`.
- `max_positions_per_user = 20`.

### 6.3 Halt mechanism (after bug #3 fix)

Two independent halt reasons compose via `OR`:

**`VOL_SPIKE`:** triggered when realised vol over the last 5min exceeds `vol_spike_multiplier × ewma_vol`.
- `vol_spike_multiplier = 3.0`.
- `vol_spike_cooldown = 300s` (5 min auto-clear).

**`STALE_DATA`:** triggered by `_stale_price_watcher_loop` when any tracked asset's `last_exchange_update` is older than `STALE_PRICE_THRESHOLD_SEC`.
- Default threshold = 60s.
- Default cooldown = 5s (re-armed each watcher tick that observes stale data; lapses 5s after data returns fresh — debounces feed flapping).
- Watcher tick interval = 5s. Invariant: `interval ≤ cooldown`.

**`is_halted`:**
$$
\mathrm{is\_halted} = (\mathrm{now} < \max(\mathrm{vol\_halt\_until},\ \mathrm{stale\_data\_halt\_until}))
$$

**Behaviour while halted:** All background loops (`_risk_loop`, `_hedge_loop`, `_funding_loop`) skip their work — no liquidations, no hedging, no funding settlement — until the halt clears. New orders blocked at order-engine level; closes allowed. Order rejection messages include active reasons for visibility.

### 6.4 Hedge availability gate (after H8 fix)

Before filling any market option order, `_get_effective_price` calls `hedge_engine.estimate_hedge_cost`. If `hedge_estimate["available"] == False` (Pacifica orderbook can't absorb the required perp delta), the order is rejected with reason `"Hedge unavailable"`. Same gate already existed for limit/IOC/FOK paths.

---

## 7. Funding Engine

### 7.1 Settlement

For each open position with `last_funding_ts` outside the idempotency window:
1. Fetch mark TWAP over the prior hour from `state.get_mark_twap(key, window_seconds=3600)`.
2. Compute `payment = sign × clip((mark_twap − payoff) / 24, ±cap × K) × |size|` per §2.
3. **Atomically**: update position (`accumulated_funding += payment`, `last_funding_ts = now`) and insert a `FundingEvent` row in the same SQL transaction.
4. Cash settles only at close — accrued funding flows from `accumulated_funding` into `cash_delta` at close per §5.2.

### 7.2 Idempotency window (after H9 fix)

If `now − pos.last_funding_ts < IDEMPOTENCY_WINDOW_SECONDS` (default 1800s = 30 min, half the funding period), settlement for that position is **skipped**. Protects against:
- Re-settlement after backend restart (in-memory `_last_settlement_ts = 0` would otherwise re-fire immediately).
- Concurrent retries.

### 7.3 Settlement timing jitter (after H10 fix)

$$
\mathrm{seconds\_until\_next\_settlement} = (3600 + \mathrm{jitter}) - (\mathrm{now} - \mathrm{last\_settlement\_ts})
$$

`jitter` is randomized once at the end of each settlement: `jitter ~ Uniform(−J_max, +J_max)`. Default `J_max = 60s`, configurable via `FUNDING_SETTLEMENT_JITTER_SEC`. Within a single settlement period, `jitter` is constant — only the next period's deadline changes.

Purpose: prevent sandwich attacks on the predictable wall-clock settlement instant.

---

## 8. Quote Engine

For each `(asset, K, S, option_type)`:
- `mark = everlasting_price(S, K, σ_blended, r=0, f=1/8760, type)` per §2.
- `greeks = everlasting_greeks(...)` (per-position values).
- `bid = mark · (1 − spread)`, `ask = mark · (1 + spread)`. Spread is configured per asset.
- Hedge cost is added to the user-facing execution price via `_get_effective_price` for accuracy on fills.

Quote TTL: `QUOTE_TTL_SEC = 5s`. Quotes older than this are rejected as stale.

---

## 9. Hedge Engine

After every option open/close and on a 5s background loop, the protocol delta-hedges aggregate option exposure using Pacifica perps in the protocol's master account.

Per asset:
$$
\mathrm{target\_perp\_delta} = -\sum_{\mathrm{open\,positions}} \mathrm{sign}_\ell \cdot \Delta_\ell \cdot |\mathrm{size}_\ell|
$$

Threshold: `|target − current| > rebalance_threshold` triggers a market hedge order.

The `rebalance_threshold` floors at `0.0001` and scales adaptively with portfolio gamma (so wide-gamma portfolios hedge more aggressively).

If hedge submission fails, an ERROR is logged and the loop retries every 5s. **Mainnet caveat (deferred):** repeated hedge failure should escalate (e.g., halt new opens with a `BROKEN_HEDGE` reason) — currently silent retry.

---

## 10. Constants summary (defaults, all overridable via env)

| Constant | Default | Source | Configurable? |
| --- | --- | --- | --- |
| `FUNDING_PERIODS_PER_DAY` | `24` | `core/types.py` | no |
| `HOURS_PER_YEAR` | `8760` | `core/types.py` | no |
| `DEFAULT_FUNDING_PERIOD` (f) | `1/8760` years (1 hour) | `core/types.py` | no |
| `DEFAULT_N_TERMS` | `50` | `core/types.py` | no |
| `DEFAULT_RISK_FREE_RATE` (r) | `0.0` (crypto convention) | `core/types.py` | no |
| `MAX_FUNDING_RATE_BPS_PER_HOUR` | `50` (= 0.5% × K/hr) | env | yes |
| `MIN_SIGMA` | `1e-6` | `core/black_scholes.py` | no |
| `MIN_T` | `1e-12` | `core/black_scholes.py` | no |
| `IV solver bounds` | `[1e-4, 20.0]`, 200 iters | `core/black_scholes.py` | no |
| EWMA `halflife_seconds` | `3600` | `core/vol_surface.py` | no |
| EWMA `min_samples` | `10` | `core/vol_surface.py` | no |
| EWMA `min_dt_seconds` | `5.0` | `core/vol_surface.py` | no |
| EWMA `max_instant_var` | `4.0` (200% σ cap) | `core/vol_surface.py` | no |
| EWMA `seed_variance` | `0.1225` (35% σ²) | `core/vol_surface.py` | no |
| `vol_risk_premium` | `0.08` | `core/vol_surface.py` | no |
| `vol_floor` | `0.40` | `core/vol_surface.py` | no |
| `structural_skew` | `-0.50` | `core/vol_surface.py` | no |
| `skew_sensitivity` | `0.5` | `core/vol_surface.py` | no |
| `smile_sensitivity` | `4.0` | `core/vol_surface.py` | no |
| `external_stale_seconds` | `120` | `core/vol_surface.py` | no |
| `VOL_SOURCE_MAX_RATIO` (k) | `2.0`, clamped `[1, 10]` | env | yes |
| `SPOT_SHOCKS` | `[±0.10, ±0.20, ±0.30, ±0.50, 0]` | `core/margin.py` | no |
| `VOL_SHOCKS` | `[0.8, 1.0, 1.2]` | `core/margin.py` | no |
| spread sampling perturbation | `±5%` of each leg strike | `core/margin.py` | no |
| spread sampling spot grid | `±50%`, 1% steps | `core/margin.py` | no |
| margin floor coefficient | `0.05 × max(S, K) × size` | `core/margin.py` | no |
| `maintenance_margin_ratio` | `0.50` | `engine/risk_engine.py::RiskConfig` | no |
| `liquidation_margin_ratio` | `0.15` | `engine/risk_engine.py::RiskConfig` | no |
| `max_portfolio_delta` | `10.0` | `engine/risk_engine.py::RiskConfig` | no |
| `max_total_oi` | `100.0` | `engine/risk_engine.py::RiskConfig` | no |
| `max_size_per_position` | `10.0` | `engine/risk_engine.py::RiskConfig` | no |
| `max_positions_per_user` | `20` | `engine/risk_engine.py::RiskConfig` | no |
| `vol_spike_multiplier` | `3.0` | `engine/risk_engine.py::RiskConfig` | no |
| `vol_spike_cooldown` | `300s` | `engine/risk_engine.py::RiskConfig` | no |
| `STALE_PRICE_THRESHOLD_SEC` | `60` | env | yes |
| `STALE_PRICE_HALT_COOLDOWN_SEC` | `5` | env | yes |
| stale-price watcher interval | `5s` | `api/main.py` | no |
| `IDEMPOTENCY_WINDOW_SECONDS` | `1800` (30 min) | `engine/funding_engine.py` | no |
| `FUNDING_SETTLEMENT_JITTER_SEC` | `60` | env | yes |
| `mark_stale_after_seconds` (funding) | `60s` | `engine/funding_engine.py` | no |
| `QUOTE_TTL_SEC` | `5` | env | yes |
| `MARKET_DATA_STALE_SEC` | `60` | env | yes |
| Hedge loop interval | `5s` | `api/main.py` | no |
| Risk loop interval | `5s` | `api/main.py` | no |
| Funding settlement period | `3600s` (1 hour) | `engine/funding_engine.py` | no |

---

## 11. Things to ask Supergrok to verify (suggested)

1. **Everlasting series correctness.** Show that for `r = 0`, `(1/2)^n · BS(T = n·f)` summed over `n = 1..∞` equals the closed-form continuous-time funding-payoff arbitrage value. We use truncated `N = 50`; verify the truncation error is well below float ULP.

2. **Funding rate cap.** Is `0.5% × K/hr` reasonable for crypto everlastings? Compare against Paradigm's published numbers and Perp Protocol's funding caps (typically 0.75%/hr).

3. **EWMA halflife.** 1-hour halflife on tick data: does this provide enough smoothing without lagging real regime shifts? For BTC, what fraction of moves are captured vs. lagged?

4. **Vol blend bound.** With `k = 2`, output `∈ [0.75·internal, 1.5·internal]` for any external. Is that bound tight enough for mainnet? Should `k` be tighter (e.g., 1.5) until a third source is added?

5. **SPAN scenarios.** Are `±50%` spot shocks adequate for crypto tails? Recent stress events: March 2020 (-50% intraday), May 2021 (-30% in hours), FTX (-30% peak-to-trough across days). Do we need `±70%` or `±100%`?

6. **Equity formula.** Verify the move from `cash + Σ (mark − entry)·size` to `cash + Σ sign·mark·size` correctly handles offsetting positions (long + short same K) and partial closes.

7. **Halt gate completeness.** With `is_halted` short-circuiting `_risk_loop`, `_hedge_loop`, `_funding_loop`, are there any other code paths that could read stale spot prices and cause harm?

8. **Funding atomicity.** The atomic position-update + event-insert in `state.settle_funding_atomic` guarantees no double-charge on crash mid-settlement. Verify the idempotency window (30 min) is sufficient for any reasonable retry pattern.

9. **Settlement jitter.** ±60s of jitter on a 1-hour settlement period. Is that enough randomness to defeat sandwich attacks given typical block times and order-flow latency? Should it be ±120s or ±300s?

10. **Builder code defaults.** Auto-detect testnet → empty, mainnet → user-set value. Any edge cases this misses (e.g., Pacifica running a third "staging" environment)?

---

## 12. Source-of-truth file map

| File | Contents |
| --- | --- |
| `core/black_scholes.py` | BS price, Greeks, IV inversion. |
| `core/everlasting.py` | Paradigm series, funding rate, equivalent DTE. |
| `core/everlasting_reference.py` | Independent reference impl (tests-only oracle). |
| `core/vol_surface.py` | EWMA, internal IV, external IV blending. |
| `core/margin.py` | SPAN scenarios, single & spread margin. |
| `core/types.py` | Greeks dataclass, OptionType, constants. |
| `engine/state.py` | DB persistence, atomic helpers, equity. |
| `engine/accounting.py` | Pure cash-flow math (open / close deltas, position value). |
| `engine/risk_engine.py` | Margin states, capacity, halt machinery. |
| `engine/funding_engine.py` | Settlement loop, atomicity, jitter, idempotency. |
| `engine/options_book.py` | Position lifecycle (open / close), invariants. |
| `engine/order_engine.py` | Order matching, hedge gate, market/limit/IOC/FOK paths. |
| `engine/hedge_engine.py` | Pacifica perp hedging. |
| `api/main.py` | Lifespan, background loops, halts wiring. |

---

**Last verified:** 2026-05-03 against commits up to current working tree.
**Test coverage:** 1308 passed, 18 skipped (integration tests, opt-in via `RUN_INTEGRATION_TESTS=1`).
