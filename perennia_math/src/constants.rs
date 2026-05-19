//! Numeric constants for `perennia_math`.
//!
//! All tunables, solver bounds, time conversions, and SPAN inputs live here.
//! Domain modules `use` the constants they consume.
//!
//! Naming convention: `DEFAULT_*` for values that are also configurable per
//! call via input structs (e.g. `DEFAULT_MAINTENANCE_PCT`,
//! `DEFAULT_EVERLASTING_N_TERMS`); these are intended for external callers.
//! Names without `DEFAULT_` are model invariants or solver internals —
//! they are `pub` so downstream Rust callers can introspect or assert on
//! them, but they are not intended as tunable parameters.

// --- Time ---
pub const HOURS_PER_YEAR: f64 = 8760.0;
pub const FUNDING_PERIODS_PER_DAY: f64 = 24.0;
pub const DEFAULT_FUNDING_PERIOD: f64 = 1.0 / HOURS_PER_YEAR;

// --- Black-Scholes guards + analytical constants ---
pub const MIN_SIGMA: f64 = 1e-6;
pub const MIN_T: f64 = 1e-12;
pub const INV_SQRT_2PI: f64 = 0.398_942_280_401_432_7;
pub const SQRT_2: f64 = std::f64::consts::SQRT_2;
pub const VEGA_PER_VOL_POINT: f64 = 0.01;
pub const RHO_PER_RATE_POINT: f64 = 0.01;

// --- Implied-vol solver ---
pub const IV_TOL: f64 = 1e-8;
pub const IV_MAX_NEWTON_ITER: usize = 100;
pub const IV_MAX_BISECT_ITER: usize = 200;
pub const IV_SIGMA_FLOOR: f64 = 1e-10;
pub const IV_SIGMA_SEED_FALLBACK: f64 = 0.001;
pub const IV_VEGA_FLOOR: f64 = 1e-12;
pub const IV_SIGMA_MIN: f64 = 1e-6;
pub const IV_SIGMA_MAX: f64 = 10.0;
pub const IV_BISECT_LO: f64 = 1e-4;
pub const IV_BISECT_HI: f64 = 20.0;
pub const IV_BISECT_FAIL_FACTOR: f64 = 100.0;

// --- Everlasting ---
pub const DEFAULT_EVERLASTING_N_TERMS: usize = 50;
pub const EVERLASTING_DECAY: f64 = 0.5;

/// Geometric weights `(1/2)^n` for `n = 1..=DEFAULT_EVERLASTING_N_TERMS`.
/// Computed at compile time. Sum is `1 - (1/2)^N ≈ 1 - 8.88e-16` for N=50.
pub const EVERLASTING_WEIGHTS: [f64; DEFAULT_EVERLASTING_N_TERMS] = {
    let mut w = [0.0_f64; DEFAULT_EVERLASTING_N_TERMS];
    let mut n = 1usize;
    let mut pow = EVERLASTING_DECAY;
    while n <= DEFAULT_EVERLASTING_N_TERMS {
        w[n - 1] = pow;
        pow *= EVERLASTING_DECAY;
        n += 1;
    }
    w
};

// --- Margin / SPAN ---
/// Lower bound on short-position initial margin, applied as
/// `MARGIN_FLOOR_PCT × |size| × max(S, K)`. Prevents the SPAN reduction
/// from producing artificially low margin for deep-OTM short positions
/// where every shock scenario yields near-zero loss.
pub const MARGIN_FLOOR_PCT: f64 = 0.05;
pub const DEFAULT_MAINTENANCE_PCT: f64 = 0.75;
pub const VOL_SHOCK_FLOOR: f64 = 0.01;
/// Batch sizes below this threshold skip outer rayon parallelism in
/// `compute_position_margin_batch` — task-dispatch overhead exceeds the
/// benefit for tiny batches. Inner parallelism (over 45 SPAN scenarios)
/// is still used in both branches.
pub const BATCH_PARALLEL_THRESHOLD: usize = 8;

pub const SPOT_SHOCKS: [f64; 15] = [
    -0.80, -0.60, -0.50, -0.40, -0.30, -0.20, -0.10,
    0.0,
    0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.80,
];
pub const VOL_SHOCKS: [f64; 3] = [0.8, 1.0, 1.2];

/// Cartesian product `SPOT_SHOCKS × VOL_SHOCKS`, materialized at compile time.
/// Saves a 45-element `Vec` allocation per margin call (the previous form
/// rebuilt this list inside every `compute_position_margin` and
/// `compute_spread_margin` invocation).
pub const SPAN_SCENARIOS: [(f64, f64); SPOT_SHOCKS.len() * VOL_SHOCKS.len()] = {
    let mut arr = [(0.0_f64, 0.0_f64); SPOT_SHOCKS.len() * VOL_SHOCKS.len()];
    let mut idx = 0;
    let mut s = 0;
    while s < SPOT_SHOCKS.len() {
        let mut v = 0;
        while v < VOL_SHOCKS.len() {
            arr[idx] = (SPOT_SHOCKS[s], VOL_SHOCKS[v]);
            idx += 1;
            v += 1;
        }
        s += 1;
    }
    arr
};

// --- Liquidation solver ---
pub const LIQ_MAX_BISECT_ITER: usize = 100;
pub const LIQ_SOLVENCY_TOLERANCE: f64 = 0.99;
/// Sentinel values returned by the liquidation bisection's equity / margin
/// closures when `s_test ≤ 0`. Each is chosen large enough (in the relevant
/// sign) to dominate any realistic equity or margin number, so the bisector
/// always narrows away from the invalid region.
pub const LIQ_INVALID_SPOT_EQUITY: f64 = -1e18;
pub const LIQ_INVALID_SPOT_MARGIN: f64 = 1e18;
pub const LIQ_SEARCH_UP_FACTOR: f64 = 5.0;
pub const LIQ_SEARCH_DOWN_FACTOR: f64 = 0.01;

// --- Spread sample grid ---
pub const SPREAD_STRIKE_WIDTH: f64 = 0.05;
pub const SPREAD_SPOT_GRID_PCT: i32 = 50;
pub const SPREAD_GRID_DEDUP_TOL: f64 = 1e-9;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn weights_sum_close_to_one() {
        let sum: f64 = EVERLASTING_WEIGHTS.iter().sum();
        assert!((sum - 1.0).abs() < 1e-15, "weight sum {sum} differs from 1");
    }

    #[test]
    fn span_scenarios_has_45_entries() {
        assert_eq!(SPAN_SCENARIOS.len(), 45);
    }

    #[test]
    fn default_funding_period_is_one_hour() {
        assert!((DEFAULT_FUNDING_PERIOD - 1.0 / 8760.0).abs() < 1e-18);
    }
}
