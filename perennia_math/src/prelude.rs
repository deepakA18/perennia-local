//! Convenience re-exports for downstream Rust callers.
//!
//! `use perennia_math::prelude::*;` brings the common public surface into
//! scope: input structs, kernel functions, domain types, and the
//! `WorstScenario` enum.

pub use crate::types::{Greeks, Leg, MarginResult, OptionType, Side, WorstScenario};

pub use crate::black_scholes::{
    BsInputs,
    bs_greeks,
    bs_price,
    bs_price_and_greeks,
    implied_vol,
    intrinsic,
};

pub use crate::everlasting::{
    EverlastingInputs,
    everlasting_greeks,
    everlasting_price,
    everlasting_price_and_greeks,
    funding_rate,
};

pub use crate::margin::{
    PositionMarginInputs,
    compute_position_margin,
    compute_position_margin_batch,
    compute_spread_margin,
    liquidation_price,
};

#[cfg(test)]
mod tests {
    // Smoke test: `use crate::prelude::*;` must bring the documented surface
    // into scope and produce a usable result without further imports.
    #[test]
    fn prelude_glob_compiles_and_runs() {
        use crate::prelude::*;

        let bs = BsInputs {
            s: 50_000.0,
            k: 50_000.0,
            t: 1.0 / 8760.0,
            sigma: 0.6,
            r: 0.0,
            option_type: OptionType::Call,
        };
        let price = bs.price();
        assert!(price > 0.0);

        let _g: Greeks = bs.greeks();
        let _ws = WorstScenario::PremiumPaid;
    }
}
