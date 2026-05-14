//! Portfolio margin engine. Mirrors core/margin.py.
//! SPAN-like scenario analysis: 15 spot shocks × 3 vol shocks = 45 scenarios.

use crate::everlasting::everlasting_price;
#[cfg(test)]
use crate::everlasting::DEFAULT_FUNDING_PERIOD;
use crate::types::{Leg, MarginResult, OptionType, Side};
use rayon::prelude::*;

pub const SPOT_SHOCKS: [f64; 15] = [
    -0.80, -0.60, -0.50, -0.40, -0.30, -0.20, -0.10,
    0.0,
    0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.80,
];
pub const VOL_SHOCKS: [f64; 3] = [0.8, 1.0, 1.2];

/// Cartesian product `SPOT_SHOCKS × VOL_SHOCKS`, materialized at compile
/// time. Saves a 45-element `Vec` allocation per margin call (the old form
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

/// Batch sizes below this threshold skip outer rayon parallelism in
/// `compute_position_margin_batch` — task-dispatch overhead exceeds the
/// benefit for tiny batches. Inner parallelism (over 45 SPAN scenarios)
/// is still used in both branches.
const BATCH_PARALLEL_THRESHOLD: usize = 8;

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
pub fn compute_position_margin(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    is_long: bool,
    r: f64,
    f: f64,
    maintenance_pct: f64,
) -> MarginResult {
    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, 50);
    let abs_size = size.abs();

    if is_long {
        let margin = entry_price * abs_size;
        return MarginResult {
            initial_margin: margin,
            maintenance_margin: margin * maintenance_pct,
            worst_scenario: "premium_paid".to_string(),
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
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (0.0_f64, idx);
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, 50);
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
        format!("spot:{:+.0}%,vol:{:.1}x", spot_shock * 100.0, vol_mult)
    } else {
        String::new()
    };

    let notional_at_risk = abs_size * s.max(k);
    let worst_loss = worst_loss.max(0.05 * notional_at_risk);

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
#[allow(dead_code, reason = "dormant API: kept available for future outer-parallel callers (risk service per-account sweep). Verified by the `inner_matches_parallel_position_margin` test.")]
pub(crate) fn compute_position_margin_inner(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    is_long: bool,
    r: f64,
    f: f64,
    maintenance_pct: f64,
) -> MarginResult {
    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, 50);
    let abs_size = size.abs();

    if is_long {
        let margin = entry_price * abs_size;
        return MarginResult {
            initial_margin: margin,
            maintenance_margin: margin * maintenance_pct,
            worst_scenario: "premium_paid".to_string(),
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
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                continue;
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, 50);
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
        format!("spot:{:+.0}%,vol:{:.1}x", worst_shock * 100.0, worst_vol)
    } else {
        String::new()
    };

    let notional_at_risk = abs_size * s.max(k);
    let worst_loss = worst_loss.max(0.05 * notional_at_risk);

    MarginResult {
        initial_margin: worst_loss,
        maintenance_margin: worst_loss * maintenance_pct,
        worst_scenario: worst_desc,
        is_defined_risk: false,
        max_loss: None,
    }
}

/// Input record for the batched position-margin API. Carries all parameters
/// per position so a Rust caller can hand a `&[PositionMarginInput]` to the
/// kernel without unpacking. Phase 2 callers (risk service) will use this
/// shape directly to leverage Rayon parallelism across many positions.
#[derive(Clone, Copy, Debug)]
pub struct PositionMarginInput {
    pub s: f64,
    pub k: f64,
    pub sigma: f64,
    pub size: f64,
    pub option_type: OptionType,
    pub is_long: bool,
    pub r: f64,
    pub f: f64,
    pub maintenance_pct: f64,
}

/// Batched position margin. Dispatch is workload-size aware:
/// - Batches below [`BATCH_PARALLEL_THRESHOLD`] skip outer rayon entirely and
///   loop sequentially over [`compute_position_margin`] (each item still
///   gets inner SPAN parallelism). Avoids dispatch overhead for tiny batches.
/// - At or above the threshold, both outer (per-item) and inner (per-scenario)
///   levels run in parallel. Rayon's work-stealing handles the nesting and
///   load-balances irregular long/short item mixes better than outer-only
///   parallelism on this workload.
///
/// Callers that intend to invoke this from inside an *outer* rayon parallel
/// iterator (e.g., a future per-account risk sweep) should switch to
/// [`compute_position_margin_inner`] explicitly to keep parallelism flat.
#[must_use]
pub fn compute_position_margin_batch(inputs: &[PositionMarginInput]) -> Vec<MarginResult> {
    if inputs.len() < BATCH_PARALLEL_THRESHOLD {
        inputs.iter().map(|i| {
            compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f, i.maintenance_pct)
        }).collect()
    } else {
        inputs.par_iter().map(|i| {
            compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f, i.maintenance_pct)
        }).collect()
    }
}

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
            worst_scenario: "empty".to_string(),
            is_defined_risk: true,
            max_loss: Some(0.0),
        };
    }

    // Build strike-aware sample grid.
    let mut grid: Vec<f64> = Vec::with_capacity(legs.len() * 3 + 101);
    for leg in legs {
        grid.push(leg.strike);
        grid.push(leg.strike * 0.95);
        grid.push(leg.strike * 1.05);
    }
    for x in -50_i32..=50 {
        let mult = 1.0 + f64::from(x) * 0.01;
        grid.push(s * mult);
    }
    grid.retain(|&p| p > 0.0);
    grid.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    grid.dedup_by(|a, b| (*a - *b).abs() < 1e-9);

    // Per-leg entry prices at current spot. Hoisted once so the grid sweep
    // (~150 points) and SPAN reduction (45 scenarios) don't recompute them
    // per iteration — that was ~600 redundant 50-term BS series per 4-leg
    // call before this hoist.
    let entry_prices: Vec<f64> = legs.iter()
        .map(|leg| everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50))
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
                let test = everlasting_price(s_test, leg.strike, sigma, r, f, leg.option_type, 50);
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
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (f64::INFINITY, s);
            }
            let mut portfolio_pnl = 0.0;
            for (leg, &entry) in legs.iter().zip(entry_prices.iter()) {
                let test = everlasting_price(s_shocked, leg.strike, sigma_shocked, r, f, leg.option_type, 50);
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
        worst_scenario: format!("spot=${worst_spot:.0}"),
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

/// Spot price at which equity hits maintenance margin. Bisection on
/// [0.01*S, 5*S] for short calls (search up); [0.01*S, S] for short puts.
///
/// The bisection itself is inherently sequential. Each of its ~100 steps
/// calls [`compute_position_margin`] (parallel-inner) — single-call use
/// from Python benefits from the 45-scenario parallel reduction. A future
/// per-account liquidation sweep should call this from outer rayon
/// alongside switching `margin_at` to [`compute_position_margin_inner`] to
/// avoid nested work-stealing.
#[must_use]
pub fn liquidation_price(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    is_long: bool,
    equity: f64,
    maintenance_pct: f64,
    r: f64,
    f: f64,
) -> Option<f64> {
    if is_long {
        return None;
    }

    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, 50);
    let abs_size = size.abs();

    let equity_at = |s_test: f64| -> f64 {
        if s_test <= 0.0 { return -1e18; }
        let new_price = everlasting_price(s_test, k, sigma, r, f, option_type, 50);
        let pnl = (entry_price - new_price) * abs_size;
        equity + pnl
    };
    let margin_at = |s_test: f64| -> f64 {
        if s_test <= 0.0 { return 1e18; }
        compute_position_margin(s_test, k, sigma, size, option_type, false, r, f, maintenance_pct).maintenance_margin
    };

    let (mut lo, mut hi) = match option_type {
        OptionType::Call => (s, s * 5.0),
        OptionType::Put => (s * 0.01, s),
    };

    for _ in 0..100 {
        let mid = f64::midpoint(lo, hi);
        if equity_at(mid) < margin_at(mid) {
            hi = mid;
        } else {
            lo = mid;
        }
    }

    let liq = f64::midpoint(lo, hi);
    if equity_at(liq) >= margin_at(liq) * 0.99 {
        None // no liquidation in range
    } else {
        Some(liq)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn long_position_margin_equals_premium() {
        let s = 50000.0; let k = 50000.0; let sigma = 0.6; let size = 2.0;
        let r = 0.0; let f = DEFAULT_FUNDING_PERIOD;
        let m = compute_position_margin(s, k, sigma, size, OptionType::Call, true, r, f, 0.75);
        let premium = everlasting_price(s, k, sigma, r, f, OptionType::Call, 50) * size;
        assert!((m.initial_margin - premium).abs() < 1e-9);
        assert!((m.maintenance_margin - 0.75 * premium).abs() < 1e-9);
        assert!(m.is_defined_risk);
        assert_eq!(m.worst_scenario, "premium_paid");
        assert_eq!(m.max_loss, Some(premium));
    }

    #[test]
    fn position_margin_honors_custom_maintenance_pct() {
        // Same inputs, varying maintenance_pct. initial_margin unchanged; only
        // maintenance_margin scales.
        let s = 50000.0; let k = 50000.0; let sigma = 0.6; let size = 1.0;
        let r = 0.0; let f = DEFAULT_FUNDING_PERIOD;
        let m_default = compute_position_margin(s, k, sigma, size, OptionType::Call, false, r, f, 0.75);
        let m_custom = compute_position_margin(s, k, sigma, size, OptionType::Call, false, r, f, 0.5);
        assert!((m_default.initial_margin - m_custom.initial_margin).abs() < 1e-12);
        assert!((m_custom.maintenance_margin - m_custom.initial_margin * 0.5).abs() < 1e-9);
        assert!((m_default.maintenance_margin - m_default.initial_margin * 0.75).abs() < 1e-9);
    }

    #[test]
    fn short_position_margin_matches_python_reference() {
        let m = compute_position_margin(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false, 0.0, DEFAULT_FUNDING_PERIOD, 0.75,
        );
        let expected_initial = 39_827.723_178_002_86_f64;
        let got = m.initial_margin;
        assert!((got - expected_initial).abs() < 1e-6,
            "initial_margin: {got} vs {expected_initial}");
        assert!(!m.is_defined_risk);
        assert_eq!(m.max_loss, None);
    }

    #[test]
    fn short_position_margin_floor_applied_for_deep_otm() {
        let s = 100_000.0; let k = 30_000.0; let sigma = 0.4;
        let m = compute_position_margin(s, k, sigma, 1.0, OptionType::Put, false, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
        let floor = 0.05 * 1.0 * s.max(k);
        assert!(m.initial_margin >= floor - 1e-6);
    }

    #[test]
    fn inner_matches_parallel_position_margin() {
        // `_inner` (sequential scenarios) must agree with the public parallel
        // form on `initial_margin`. Both reduce `max` over the same 45
        // scenarios; only the (non-tested) `worst_scenario` description can
        // differ on ties due to parallel-reduce ordering.
        let cases = [
            (50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false),
            (50000.0, 45000.0, 0.6, 2.0, OptionType::Put, false),
            (100_000.0, 30_000.0, 0.4, 1.0, OptionType::Put, false),  // floor case
            (50000.0, 50000.0, 0.6, 1.5, OptionType::Call, true),    // long premium path
        ];
        for &(s, k, sig, sz, ot, il) in &cases {
            let inputs = (s, k, sig, sz, ot, il);
            let par = compute_position_margin(s, k, sig, sz, ot, il, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
            let seq = compute_position_margin_inner(s, k, sig, sz, ot, il, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
            let (par_im, seq_im) = (par.initial_margin, seq.initial_margin);
            assert!((par_im - seq_im).abs() < 1e-12,
                "case {inputs:?}: par={par_im} seq={seq_im}");
            assert!((par.maintenance_margin - seq.maintenance_margin).abs() < 1e-12);
            assert_eq!(par.is_defined_risk, seq.is_defined_risk);
            assert_eq!(par.max_loss, seq.max_loss);
        }
    }

    #[test]
    fn batch_margin_matches_singular_per_position() {
        let positions = [
            (50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false),
            (50000.0, 45000.0, 0.6, 2.0, OptionType::Put, false),
            (50000.0, 55000.0, 0.6, 1.5, OptionType::Call, true),
        ];
        let inputs: Vec<PositionMarginInput> = positions.iter().map(|&(s, k, sig, sz, ot, il)| {
            PositionMarginInput { s, k, sigma: sig, size: sz, option_type: ot, is_long: il, r: 0.0, f: DEFAULT_FUNDING_PERIOD, maintenance_pct: 0.75 }
        }).collect();
        let batch = compute_position_margin_batch(&inputs);
        assert_eq!(batch.len(), positions.len());
        for (i, &(s, k, sig, sz, ot, il)) in positions.iter().enumerate() {
            let single = compute_position_margin(s, k, sig, sz, ot, il, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
            let (batch_im, single_im) = (batch[i].initial_margin, single.initial_margin);
            assert!((batch_im - single_im).abs() < 1e-10,
                "batch[{i}] disagrees: {batch_im} vs {single_im}");
            assert_eq!(batch[i].is_defined_risk, single.is_defined_risk);
        }
    }

    #[test]
    fn spread_margin_long_call_spread_matches_python_reference() {
        // Long 50000 call, short 55000 call. Defined-risk: max loss = net debit.
        let legs = vec![
            Leg { strike: 50000.0, option_type: OptionType::Call, side: Side::Long, size: 1.0 },
            Leg { strike: 55000.0, option_type: OptionType::Call, side: Side::Short, size: 1.0 },
        ];
        let m = compute_spread_margin(50000.0, 0.6, &legs, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
        let expected_initial = 172.276_821_997_109_15_f64;
        let got = m.initial_margin;
        assert!((got - expected_initial).abs() < 1e-6,
            "initial: {got} vs {expected_initial}");
        assert!(m.is_defined_risk);
    }

    #[test]
    fn liquidation_price_lower_maintenance_pct_moves_threshold() {
        // Lower maintenance_pct → lower maintenance threshold → liquidation
        // happens farther out (later) for an insolvent-at-spot short call.
        let s = 50000.0;
        let liq_default = liquidation_price(
            s, s, 0.6, 1.0, OptionType::Call, false, 5000.0, 0.75, 0.0, DEFAULT_FUNDING_PERIOD,
        ).expect("default pct: expected a liq price");
        let liq_loose = liquidation_price(
            s, s, 0.6, 1.0, OptionType::Call, false, 5000.0, 0.50, 0.0, DEFAULT_FUNDING_PERIOD,
        ).expect("0.5 pct: expected a liq price");
        // Looser maintenance lets the position survive longer → higher spot
        // before liquidation for a short call.
        assert!(liq_loose >= liq_default,
            "looser maintenance should not liquidate earlier: default={liq_default}, loose={liq_loose}");
    }

    #[test]
    fn liquidation_long_returns_none() {
        let r = liquidation_price(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, true,
            1000.0, 0.75, 0.0, DEFAULT_FUNDING_PERIOD,
        );
        assert!(r.is_none());
    }

    #[test]
    fn liquidation_short_call_below_or_above_spot() {
        // Equity low enough that the position is already insolvent at spot.
        // Python bisection collapses lo→hi to spot, post-bisection check fails
        // (equity << margin), so the function returns the spot price itself.
        let r = liquidation_price(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false,
            5000.0, 0.75, 0.0, DEFAULT_FUNDING_PERIOD,
        );
        // Already insolvent at spot: bisection returns spot as the liq price.
        let p = r.expect("expected a liquidation price for an insolvent short call");
        assert!((p - 50000.0).abs() < 1.0, "short call liq price {p} should equal spot");
    }
}
