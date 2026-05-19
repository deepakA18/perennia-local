//! Multi-leg portfolio (spread) margin.

use crate::constants::{
    DEFAULT_EVERLASTING_N_TERMS, SPREAD_GRID_DEDUP_TOL, SPREAD_SPOT_GRID_PCT,
    SPREAD_STRIKE_WIDTH,
};
use crate::everlasting::everlasting_price;
use crate::types::{Leg, MarginResult, OptionType, Side, WorstScenario};
use rayon::prelude::*;

use super::scenarios::{SPAN_SCENARIOS, vol_shock_valid};

/// Multi-leg portfolio margin. Defined-risk strategies (vertical spreads,
/// condors, butterflies) get max_loss; uncovered short exposure → unlimited.
/// `maintenance_pct` controls maintenance-margin fraction (default 0.75).
#[must_use]
pub fn compute_spread_margin(
    s: f64,
    sigma: f64,
    legs: &[Leg],
    r: f64,
    f: f64,
    maintenance_pct: f64,
) -> MarginResult {
    if legs.is_empty() {
        return MarginResult {
            initial_margin: 0.0,
            maintenance_margin: 0.0,
            worst_scenario: WorstScenario::Empty,
            is_defined_risk: true,
            max_loss: Some(0.0),
        };
    }

    // Build strike-aware sample grid.
    let grid_capacity = legs.len() * 3 + (SPREAD_SPOT_GRID_PCT as usize) * 2 + 1;
    let mut grid: Vec<f64> = Vec::with_capacity(grid_capacity);
    for leg in legs {
        grid.push(leg.strike);
        grid.push(leg.strike * (1.0 - SPREAD_STRIKE_WIDTH));
        grid.push(leg.strike * (1.0 + SPREAD_STRIKE_WIDTH));
    }
    for x in -SPREAD_SPOT_GRID_PCT..=SPREAD_SPOT_GRID_PCT {
        let mult = 1.0 + f64::from(x) * 0.01;
        grid.push(s * mult);
    }
    grid.retain(|&p| p > 0.0);
    grid.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    grid.dedup_by(|a, b| (*a - *b).abs() < SPREAD_GRID_DEDUP_TOL);

    // Per-leg entry prices at current spot. Hoisted once so the grid sweep
    // (~150 points) and SPAN reduction (45 scenarios) don't recompute them
    // per iteration — that was ~600 redundant 50-term BS series per 4-leg
    // call before this hoist.
    let entry_prices: Vec<f64> = legs.iter()
        .map(|leg| everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, DEFAULT_EVERLASTING_N_TERMS))
        .collect();

    // Pure spot sweep at current vol — parallel reduction over (pnl, spot).
    // `min` over pnl is associative & commutative; tiebreak by lower spot for
    // deterministic worst_spot when two grid points produce identical pnl.
    let (sweep_worst_pnl, sweep_worst_spot) = grid
        .par_iter()
        .filter(|&&s_test| s_test > 0.0)
        .map(|&s_test| {
            let mut portfolio_pnl = 0.0;
            for (leg, &entry) in legs.iter().zip(entry_prices.iter()) {
                let test = everlasting_price(s_test, leg.strike, sigma, r, f, leg.option_type, DEFAULT_EVERLASTING_N_TERMS);
                portfolio_pnl += (test - entry) * leg.size * leg.sign();
            }
            (portfolio_pnl, s_test)
        })
        .reduce(
            || (f64::INFINITY, s),
            |a, b| {
                #[allow(clippy::float_cmp, reason = "exact equality is intentional as deterministic tiebreaker when two parallel scenarios produce the same pnl")]
                if b.0 < a.0 || (b.0 == a.0 && b.1 < a.1) { b } else { a }
            },
        );

    let mut worst_pnl = sweep_worst_pnl;
    let mut worst_spot = sweep_worst_spot;

    // SPAN-style vol×spot scenarios — parallel reduction, same shape as the
    // spot sweep above. Merged with the running (worst_pnl, worst_spot)
    // after the reduce. Iterates the compile-time `SPAN_SCENARIOS` const.
    let (span_worst_pnl, span_worst_spot) = SPAN_SCENARIOS
        .par_iter()
        .map(|&(spot_shock, vol_mult)| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || !vol_shock_valid(sigma_shocked) {
                return (f64::INFINITY, s);
            }
            let mut portfolio_pnl = 0.0;
            for (leg, &entry) in legs.iter().zip(entry_prices.iter()) {
                let test = everlasting_price(s_shocked, leg.strike, sigma_shocked, r, f, leg.option_type, DEFAULT_EVERLASTING_N_TERMS);
                portfolio_pnl += (test - entry) * leg.size * leg.sign();
            }
            (portfolio_pnl, s_shocked)
        })
        .reduce(
            || (f64::INFINITY, s),
            |a, b| {
                #[allow(clippy::float_cmp, reason = "exact equality is intentional as deterministic tiebreaker when two parallel scenarios produce the same pnl")]
                if b.0 < a.0 || (b.0 == a.0 && b.1 < a.1) { b } else { a }
            },
        );

    #[allow(clippy::float_cmp, reason = "exact equality is intentional as deterministic tiebreaker when two parallel scenarios produce the same pnl")]
    if span_worst_pnl < worst_pnl || (span_worst_pnl == worst_pnl && span_worst_spot < worst_spot) {
        worst_pnl = span_worst_pnl;
        worst_spot = span_worst_spot;
    }

    let max_loss = if worst_pnl < 0.0 { worst_pnl.abs() } else { 0.0 };
    let is_defined = is_defined_risk(legs);

    let mut premium_floor = 0.0;
    for (leg, &p) in legs.iter().zip(entry_prices.iter()) {
        if leg.side == Side::Long {
            premium_floor += p * leg.size;
        }
    }

    let margin = max_loss.max(premium_floor).max(0.0);

    MarginResult {
        initial_margin: margin,
        maintenance_margin: margin * maintenance_pct,
        worst_scenario: WorstScenario::SpotPoint { spot: worst_spot },
        is_defined_risk: is_defined,
        max_loss: if is_defined { Some(max_loss) } else { None },
    }
}

fn is_defined_risk(legs: &[Leg]) -> bool {
    if legs.is_empty() { return true; }
    if legs.iter().all(|l| l.side == Side::Long) { return true; }

    for ot in [OptionType::Call, OptionType::Put] {
        let total_short: f64 = legs.iter()
            .filter(|l| l.option_type == ot && l.side == Side::Short)
            .map(|l| l.size).sum();
        let total_long: f64 = legs.iter()
            .filter(|l| l.option_type == ot && l.side == Side::Long)
            .map(|l| l.size).sum();
        if total_short > total_long { return false; }
    }
    true
}
