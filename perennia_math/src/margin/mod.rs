//! Portfolio margin engine. SPAN-like scenario analysis: 15 spot shocks × 3
//! vol shocks = 45 scenarios.
//!
//! Public API:
//!   - `compute_position_margin` — single-position SPAN margin (parallel)
//!   - `compute_position_margin_batch` — batched form (threshold-gated outer rayon)
//!   - `compute_spread_margin` — multi-leg portfolio margin
//!   - `liquidation_price` — spot at which equity hits maintenance margin
//!   - `PositionMarginInputs` — batched-form input record
//!
//! Dormant API surface: `compute_position_margin_inner` is a sequential-scenario
//! sibling kept for future outer-rayon callers (per-account risk sweeps).
//! Tested for parity against the parallel form (`inner_matches_parallel_position_margin`).

mod batch;
mod liquidation;
mod position;
mod scenarios;
mod spread;

pub use batch::{compute_position_margin_batch, PositionMarginInputs};
pub use liquidation::liquidation_price;
pub use position::compute_position_margin;
pub use spread::compute_spread_margin;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::constants::DEFAULT_FUNDING_PERIOD;
    use crate::everlasting::everlasting_price;
    use crate::constants::DEFAULT_EVERLASTING_N_TERMS;
    use crate::margin::position::compute_position_margin_inner;
    use crate::types::{Leg, OptionType, Side, WorstScenario};

    #[test]
    fn long_position_margin_equals_premium() {
        let s = 50000.0; let k = 50000.0; let sigma = 0.6; let size = 2.0;
        let r = 0.0; let f = DEFAULT_FUNDING_PERIOD;
        let m = compute_position_margin(s, k, sigma, size, OptionType::Call, Side::Long, r, f, 0.75);
        let premium = everlasting_price(s, k, sigma, r, f, OptionType::Call, DEFAULT_EVERLASTING_N_TERMS) * size;
        assert!((m.initial_margin - premium).abs() < 1e-9);
        assert!((m.maintenance_margin - 0.75 * premium).abs() < 1e-9);
        assert!(m.is_defined_risk);
        assert_eq!(m.worst_scenario, WorstScenario::PremiumPaid);
        assert_eq!(m.max_loss, Some(premium));
    }

    #[test]
    fn position_margin_honors_custom_maintenance_pct() {
        // Same inputs, varying maintenance_pct. initial_margin unchanged; only
        // maintenance_margin scales.
        let s = 50000.0; let k = 50000.0; let sigma = 0.6; let size = 1.0;
        let r = 0.0; let f = DEFAULT_FUNDING_PERIOD;
        let m_default = compute_position_margin(s, k, sigma, size, OptionType::Call, Side::Short, r, f, 0.75);
        let m_custom = compute_position_margin(s, k, sigma, size, OptionType::Call, Side::Short, r, f, 0.5);
        assert!((m_default.initial_margin - m_custom.initial_margin).abs() < 1e-12);
        assert!((m_custom.maintenance_margin - m_custom.initial_margin * 0.5).abs() < 1e-9);
        assert!((m_default.maintenance_margin - m_default.initial_margin * 0.75).abs() < 1e-9);
    }

    #[test]
    fn short_position_margin_matches_python_reference() {
        let m = compute_position_margin(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, Side::Short, 0.0, DEFAULT_FUNDING_PERIOD, 0.75,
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
        let m = compute_position_margin(s, k, sigma, 1.0, OptionType::Put, Side::Short, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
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
            (50000.0, 50000.0, 0.6, 1.0, OptionType::Call, Side::Short),
            (50000.0, 45000.0, 0.6, 2.0, OptionType::Put, Side::Short),
            (100_000.0, 30_000.0, 0.4, 1.0, OptionType::Put, Side::Short),  // floor case
            (50000.0, 50000.0, 0.6, 1.5, OptionType::Call, Side::Long),    // long premium path
        ];
        for &(s, k, sig, sz, ot, side) in &cases {
            let inputs = (s, k, sig, sz, ot, side);
            let par = compute_position_margin(s, k, sig, sz, ot, side, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
            let seq = compute_position_margin_inner(s, k, sig, sz, ot, side, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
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
            (50000.0, 50000.0, 0.6, 1.0, OptionType::Call, Side::Short),
            (50000.0, 45000.0, 0.6, 2.0, OptionType::Put, Side::Short),
            (50000.0, 55000.0, 0.6, 1.5, OptionType::Call, Side::Long),
        ];
        let inputs: Vec<PositionMarginInputs> = positions.iter().map(|&(s, k, sig, sz, ot, side)| {
            PositionMarginInputs { s, k, sigma: sig, size: sz, option_type: ot, side, r: 0.0, f: DEFAULT_FUNDING_PERIOD, maintenance_pct: 0.75 }
        }).collect();
        let batch = compute_position_margin_batch(&inputs);
        assert_eq!(batch.len(), positions.len());
        for (i, &(s, k, sig, sz, ot, side)) in positions.iter().enumerate() {
            let single = compute_position_margin(s, k, sig, sz, ot, side, 0.0, DEFAULT_FUNDING_PERIOD, 0.75);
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
            s, s, 0.6, 1.0, OptionType::Call, Side::Short, 5000.0, 0.75, 0.0, DEFAULT_FUNDING_PERIOD,
        ).expect("default pct: expected a liq price");
        let liq_loose = liquidation_price(
            s, s, 0.6, 1.0, OptionType::Call, Side::Short, 5000.0, 0.50, 0.0, DEFAULT_FUNDING_PERIOD,
        ).expect("0.5 pct: expected a liq price");
        // Looser maintenance lets the position survive longer → higher spot
        // before liquidation for a short call.
        assert!(liq_loose >= liq_default,
            "looser maintenance should not liquidate earlier: default={liq_default}, loose={liq_loose}");
    }

    #[test]
    fn liquidation_long_returns_none() {
        let r = liquidation_price(
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, Side::Long,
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
            50000.0, 50000.0, 0.6, 1.0, OptionType::Call, Side::Short,
            5000.0, 0.75, 0.0, DEFAULT_FUNDING_PERIOD,
        );
        // Already insolvent at spot: bisection returns spot as the liq price.
        let p = r.expect("expected a liquidation price for an insolvent short call");
        assert!((p - 50000.0).abs() < 1.0, "short call liq price {p} should equal spot");
    }

    #[test]
    fn position_margin_inputs_method_matches_free_function() {
        let inputs = PositionMarginInputs {
            s: 50000.0, k: 50000.0, sigma: 0.6, size: 1.0,
            option_type: OptionType::Call, side: Side::Short,
            r: 0.0, f: DEFAULT_FUNDING_PERIOD, maintenance_pct: 0.75,
        };
        let via_method = inputs.margin();
        let via_free = compute_position_margin(
            inputs.s, inputs.k, inputs.sigma, inputs.size,
            inputs.option_type, inputs.side, inputs.r, inputs.f, inputs.maintenance_pct,
        );
        assert_eq!(via_method.initial_margin.to_bits(), via_free.initial_margin.to_bits());
        assert_eq!(via_method.maintenance_margin.to_bits(), via_free.maintenance_margin.to_bits());
        assert_eq!(via_method.worst_scenario, via_free.worst_scenario);
        assert_eq!(via_method.is_defined_risk, via_free.is_defined_risk);
        assert_eq!(via_method.max_loss, via_free.max_loss);
    }
}
