//! SPAN-style position margin. Long: premium paid. Short: worst-case loss
//! across 15 spot × 3 vol shocks, floored at `MARGIN_FLOOR_PCT × size × max(S, K)`.
//!
//! Two entry points:
//!   - `compute_position_margin` (parallel over the 45 scenarios)
//!   - `compute_position_margin_inner` (sequential — for callers that
//!     already own outer rayon parallelism)

use crate::constants::{DEFAULT_EVERLASTING_N_TERMS, MARGIN_FLOOR_PCT};
use crate::everlasting::everlasting_price;
use crate::types::{MarginResult, OptionType, Side, WorstScenario};
use rayon::prelude::*;

use super::scenarios::{SPAN_SCENARIOS, SPOT_SHOCKS, VOL_SHOCKS, vol_shock_valid};

/// SPAN-style position margin. Long: premium paid. Short: worst-case loss
/// across 15 spot × 3 vol shocks, floored at 5% × size × max(S, K).
/// `maintenance_pct` is the fraction of `initial_margin` retained as
/// maintenance (typically 0.75; lower values give more headroom before
/// liquidation).
///
/// Parallelizes the 45 SPAN scenarios via rayon. Callers that already run
/// inside a rayon parallel context (`compute_position_margin_batch` above
/// its size threshold, future risk-service liquidation sweeps) must use
/// [`compute_position_margin_inner`] instead to avoid nested work-stealing
/// on the global pool.
#[must_use]
#[allow(clippy::similar_names, reason = "`side` (long/short) and `size` (position magnitude) are distinct domain concepts that happen to share a 3-letter prefix")]
pub fn compute_position_margin(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    side: Side,
    r: f64,
    f: f64,
    maintenance_pct: f64,
) -> MarginResult {
    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
    let abs_size = size.abs();

    if side == Side::Long {
        let margin = entry_price * abs_size;
        return MarginResult {
            initial_margin: margin,
            maintenance_margin: margin * maintenance_pct,
            worst_scenario: WorstScenario::PremiumPaid,
            is_defined_risk: true,
            max_loss: Some(margin),
        };
    }

    // Reduction is `max` over loss (associative & commutative), so parallel
    // order doesn't change the result. Carry `(loss, scenario_idx)` through
    // the reduce — a 16-byte `Copy` tuple — and format the winning
    // description post-reduce. Saves up to 45 heap allocations per call
    // (~4500 per `liquidation_price` invocation).
    let (worst_loss, worst_idx) = SPAN_SCENARIOS
        .par_iter()
        .enumerate()
        .map(|(idx, &(spot_shock, vol_mult))| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || !vol_shock_valid(sigma_shocked) {
                return (0.0_f64, idx);
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
            let pnl = (entry_price - new_price) * abs_size;
            let loss = -pnl;
            (loss, idx)
        })
        .reduce(
            || (0.0_f64, 0usize),
            |a, b| if a.0 >= b.0 { a } else { b },
        );

    let worst_desc = if worst_loss > 0.0 {
        let (spot_shock, vol_mult) = SPAN_SCENARIOS[worst_idx];
        WorstScenario::ShockGrid { spot_shock, vol_mult }
    } else {
        WorstScenario::None
    };

    let notional_at_risk = abs_size * s.max(k);
    let worst_loss = worst_loss.max(MARGIN_FLOOR_PCT * notional_at_risk);

    MarginResult {
        initial_margin: worst_loss,
        maintenance_margin: worst_loss * maintenance_pct,
        worst_scenario: worst_desc,
        is_defined_risk: false,
        max_loss: None,
    }
}

/// Sequential-scenario sibling of [`compute_position_margin`]. Same inputs,
/// same outputs (modulo non-deterministic tie-breaking on `worst_scenario`),
/// but iterates the 45 SPAN scenarios serially. Use this from callers that
/// already own outer rayon parallelism (large `compute_position_margin_batch`
/// invocations, future per-account liquidation sweeps) so the global pool
/// isn't asked to nest work-steal.
#[must_use]
#[allow(clippy::similar_names, reason = "`side` (long/short) and `size` (position magnitude) are distinct domain concepts that happen to share a 3-letter prefix")]
#[allow(dead_code, reason = "dormant API: kept available for future outer-parallel callers (risk service per-account sweep). Verified by the `inner_matches_parallel_position_margin` test in `mod.rs`.")]
pub(crate) fn compute_position_margin_inner(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    side: Side,
    r: f64,
    f: f64,
    maintenance_pct: f64,
) -> MarginResult {
    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
    let abs_size = size.abs();

    if side == Side::Long {
        let margin = entry_price * abs_size;
        return MarginResult {
            initial_margin: margin,
            maintenance_margin: margin * maintenance_pct,
            worst_scenario: WorstScenario::PremiumPaid,
            is_defined_risk: true,
            max_loss: Some(margin),
        };
    }

    // Track winning shocks as f64 only; format the description string once
    // at the end so the hot loop allocates zero heap memory.
    let mut worst_loss = 0.0_f64;
    let mut worst_shock = 0.0_f64;
    let mut worst_vol = 0.0_f64;
    for &spot_shock in &SPOT_SHOCKS {
        for &vol_mult in &VOL_SHOCKS {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || !vol_shock_valid(sigma_shocked) {
                continue;
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
            let pnl = (entry_price - new_price) * abs_size;
            let loss = -pnl;
            if loss > worst_loss {
                worst_loss = loss;
                worst_shock = spot_shock;
                worst_vol = vol_mult;
            }
        }
    }

    let worst_desc = if worst_loss > 0.0 {
        WorstScenario::ShockGrid { spot_shock: worst_shock, vol_mult: worst_vol }
    } else {
        WorstScenario::None
    };

    let notional_at_risk = abs_size * s.max(k);
    let worst_loss = worst_loss.max(MARGIN_FLOOR_PCT * notional_at_risk);

    MarginResult {
        initial_margin: worst_loss,
        maintenance_margin: worst_loss * maintenance_pct,
        worst_scenario: worst_desc,
        is_defined_risk: false,
        max_loss: None,
    }
}
