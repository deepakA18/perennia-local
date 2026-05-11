//! Portfolio margin engine. Mirrors core/margin.py.
//! SPAN-like scenario analysis: 15 spot shocks × 3 vol shocks = 45 scenarios.

use crate::everlasting::{everlasting_price, DEFAULT_FUNDING_PERIOD};
use crate::types::{Leg, MarginResult, OptionType, Side};
use rayon::prelude::*;

pub const SPOT_SHOCKS: [f64; 15] = [
    -0.80, -0.60, -0.50, -0.40, -0.30, -0.20, -0.10,
    0.0,
    0.10, 0.20, 0.30, 0.40, 0.50, 0.60, 0.80,
];
pub const VOL_SHOCKS: [f64; 3] = [0.8, 1.0, 1.2];

/// SPAN-style position margin. Long: premium paid. Short: worst-case loss
/// across 15 spot × 3 vol shocks, floored at 5% × size × max(S, K).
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
) -> MarginResult {
    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, 50);
    let abs_size = size.abs();

    if is_long {
        let margin = entry_price * abs_size;
        return MarginResult {
            initial_margin: margin,
            maintenance_margin: margin * 0.75,
            worst_scenario: "premium_paid".to_string(),
            is_defined_risk: true,
            max_loss: Some(margin),
        };
    }

    // Build the (spot_shock, vol_mult) scenario list once, then evaluate in
    // parallel. Reduction is `max` over loss (associative & commutative), so
    // parallel order doesn't change the result.
    let scenarios: Vec<(f64, f64)> = SPOT_SHOCKS
        .iter()
        .flat_map(|&s_shock| VOL_SHOCKS.iter().map(move |&v_mult| (s_shock, v_mult)))
        .collect();

    let (worst_loss, worst_desc) = scenarios
        .into_par_iter()
        .map(|(spot_shock, vol_mult)| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (0.0_f64, String::new());
            }
            let new_price = everlasting_price(s_shocked, k, sigma_shocked, r, f, option_type, 50);
            let pnl = (entry_price - new_price) * abs_size;
            let loss = -pnl;
            let desc = if loss > 0.0 {
                format!("spot:{:+.0}%,vol:{:.1}x", spot_shock * 100.0, vol_mult)
            } else {
                String::new()
            };
            (loss, desc)
        })
        .reduce(
            || (0.0_f64, String::new()),
            |a, b| if a.0 >= b.0 { a } else { b },
        );

    let notional_at_risk = abs_size * s.max(k);
    let worst_loss = worst_loss.max(0.05 * notional_at_risk);

    MarginResult {
        initial_margin: worst_loss,
        maintenance_margin: worst_loss * 0.75,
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
}

/// Batched position margin. Sequential in Phase 1; Phase 2 risk service
/// will pass an injected ThreadPool and switch to par_iter. Even sequential
/// is faster than N PyO3 round-trips because the GIL is released once per
/// batch, not per position.
#[must_use]
pub fn compute_position_margin_batch(inputs: &[PositionMarginInput]) -> Vec<MarginResult> {
    inputs.par_iter().map(|i| {
        compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.is_long, i.r, i.f)
    }).collect()
}

/// Multi-leg portfolio margin. Defined-risk strategies (vertical spreads,
/// condors, butterflies) get max_loss; uncovered short exposure → unlimited.
#[must_use]
pub fn compute_spread_margin(
    s: f64,
    sigma: f64,
    legs: &[Leg],
    r: f64,
    f: f64,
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
    for x in -50..=50 {
        #[allow(clippy::cast_precision_loss, reason = "x in -50..=50, lossless to f64")]
        let mult = 1.0 + (x as f64) * 0.01;
        grid.push(s * mult);
    }
    grid.retain(|&p| p > 0.0);
    grid.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
    grid.dedup_by(|a, b| (*a - *b).abs() < 1e-9);

    // Pure spot sweep at current vol — parallel reduction over (pnl, spot).
    // `min` over pnl is associative & commutative; tiebreak by lower spot for
    // deterministic worst_spot when two grid points produce identical pnl.
    let (sweep_worst_pnl, sweep_worst_spot) = grid
        .par_iter()
        .filter(|&&s_test| s_test > 0.0)
        .map(|&s_test| {
            let mut portfolio_pnl = 0.0;
            for leg in legs {
                let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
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
    // after the reduce.
    let span_scenarios: Vec<(f64, f64)> = SPOT_SHOCKS
        .iter()
        .flat_map(|&s_shock| VOL_SHOCKS.iter().map(move |&v_mult| (s_shock, v_mult)))
        .collect();

    let (span_worst_pnl, span_worst_spot) = span_scenarios
        .into_par_iter()
        .map(|(spot_shock, vol_mult)| {
            let s_shocked = s * (1.0 + spot_shock);
            let sigma_shocked = sigma * vol_mult;
            if s_shocked <= 0.0 || sigma_shocked <= 0.01 {
                return (f64::INFINITY, s);
            }
            let mut portfolio_pnl = 0.0;
            for leg in legs {
                let entry = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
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
    for leg in legs {
        if leg.side == Side::Long {
            let p = everlasting_price(s, leg.strike, sigma, r, f, leg.option_type, 50);
            premium_floor += p * leg.size;
        }
    }

    let margin = max_loss.max(premium_floor).max(0.0);

    MarginResult {
        initial_margin: margin,
        maintenance_margin: margin * 0.75,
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
/// NOTE: calls `compute_position_margin` ~102× per invocation; each call
/// now dispatches 45 rayon tasks across the SPAN scenarios. Avoid calling
/// from inside a rayon parallel iterator until injectable thread-pool
/// support lands (Phase 2d) — nested rayon work-stealing can saturate the
/// global pool at scale.
#[must_use]
pub fn liquidation_price(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    is_long: bool,
    equity: f64,
    _maintenance_pct: f64, // unused: maintenance is internal to compute_position_margin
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
        compute_position_margin(s_test, k, sigma, size, option_type, false, r, f).maintenance_margin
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
        let m = compute_position_margin(s, k, sigma, size, OptionType::Call, true, r, f);
        let premium = everlasting_price(s, k, sigma, r, f, OptionType::Call, 50) * size;
        assert!((m.initial_margin - premium).abs() < 1e-9);
        assert!((m.maintenance_margin - 0.75 * premium).abs() < 1e-9);
        assert_eq!(m.is_defined_risk, true);
        assert_eq!(m.worst_scenario, "premium_paid");
        assert_eq!(m.max_loss, Some(premium));
    }

    #[test]
    fn short_position_margin_matches_python_reference() {
        let m = compute_position_margin(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false, 0.0, DEFAULT_FUNDING_PERIOD,
        );
        let expected_initial = 39827.72317800286_f64;
        assert!((m.initial_margin - expected_initial).abs() < 1e-6,
            "initial_margin: {} vs {}", m.initial_margin, expected_initial);
        assert_eq!(m.is_defined_risk, false);
        assert_eq!(m.max_loss, None);
    }

    #[test]
    fn short_position_margin_floor_applied_for_deep_otm() {
        let s = 100000.0; let k = 30000.0; let sigma = 0.4;
        let m = compute_position_margin(s, k, sigma, 1.0, OptionType::Put, false, 0.0, DEFAULT_FUNDING_PERIOD);
        let floor = 0.05 * 1.0 * s.max(k);
        assert!(m.initial_margin >= floor - 1e-6);
    }

    #[test]
    fn batch_margin_matches_singular_per_position() {
        let positions = [
            (50000.0, 50000.0, 0.6, 1.0, OptionType::Call, false),
            (50000.0, 45000.0, 0.6, 2.0, OptionType::Put, false),
            (50000.0, 55000.0, 0.6, 1.5, OptionType::Call, true),
        ];
        let inputs: Vec<PositionMarginInput> = positions.iter().map(|&(s, k, sig, sz, ot, il)| {
            PositionMarginInput { s, k, sigma: sig, size: sz, option_type: ot, is_long: il, r: 0.0, f: DEFAULT_FUNDING_PERIOD }
        }).collect();
        let batch = compute_position_margin_batch(&inputs);
        assert_eq!(batch.len(), positions.len());
        for (i, &(s, k, sig, sz, ot, il)) in positions.iter().enumerate() {
            let single = compute_position_margin(s, k, sig, sz, ot, il, 0.0, DEFAULT_FUNDING_PERIOD);
            assert!((batch[i].initial_margin - single.initial_margin).abs() < 1e-10,
                "batch[{}] disagrees: {} vs {}", i, batch[i].initial_margin, single.initial_margin);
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
        let m = compute_spread_margin(50000.0, 0.6, &legs, 0.0, DEFAULT_FUNDING_PERIOD);
        let expected_initial = 172.27682199710915_f64;
        assert!((m.initial_margin - expected_initial).abs() < 1e-6,
            "initial: {} vs {}", m.initial_margin, expected_initial);
        assert_eq!(m.is_defined_risk, true);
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
        assert!((p - 50000.0).abs() < 1.0, "short call liq price {} should equal spot", p);
    }
}
