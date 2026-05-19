//! Liquidation-price bisection. Spot at which equity hits maintenance margin.

use crate::constants::{
    DEFAULT_EVERLASTING_N_TERMS, LIQ_INVALID_SPOT_EQUITY, LIQ_INVALID_SPOT_MARGIN,
    LIQ_MAX_BISECT_ITER, LIQ_SEARCH_DOWN_FACTOR, LIQ_SEARCH_UP_FACTOR,
    LIQ_SOLVENCY_TOLERANCE,
};
use crate::everlasting::everlasting_price;
use crate::solver::{bisect, BisectStep};
use crate::types::{OptionType, Side};

use super::position::compute_position_margin;

/// Spot price at which equity hits maintenance margin. Bisection on
/// [0.01*S, 5*S] for short calls (search up); [0.01*S, S] for short puts.
///
/// The bisection itself is inherently sequential. Each of its ~100 steps
/// calls [`compute_position_margin`] (parallel-inner) — single-call use
/// from Python benefits from the 45-scenario parallel reduction. A future
/// per-account liquidation sweep should call this from outer rayon
/// alongside switching `margin_at` to `compute_position_margin_inner` to
/// avoid nested work-stealing.
#[must_use]
#[allow(clippy::similar_names, reason = "`side` (long/short) and `size` (position magnitude) are distinct domain concepts that happen to share a 3-letter prefix")]
pub fn liquidation_price(
    s: f64,
    k: f64,
    sigma: f64,
    size: f64,
    option_type: OptionType,
    side: Side,
    equity: f64,
    maintenance_pct: f64,
    r: f64,
    f: f64,
) -> Option<f64> {
    if side == Side::Long {
        return None;
    }

    let entry_price = everlasting_price(s, k, sigma, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
    let abs_size = size.abs();

    let equity_at = |s_test: f64| -> f64 {
        if s_test <= 0.0 { return LIQ_INVALID_SPOT_EQUITY; }
        let new_price = everlasting_price(s_test, k, sigma, r, f, option_type, DEFAULT_EVERLASTING_N_TERMS);
        let pnl = (entry_price - new_price) * abs_size;
        equity + pnl
    };
    let margin_at = |s_test: f64| -> f64 {
        if s_test <= 0.0 { return LIQ_INVALID_SPOT_MARGIN; }
        compute_position_margin(s_test, k, sigma, size, option_type, Side::Short, r, f, maintenance_pct).maintenance_margin
    };

    let (lo, hi) = match option_type {
        OptionType::Call => (s, s * LIQ_SEARCH_UP_FACTOR),
        OptionType::Put => (s * LIQ_SEARCH_DOWN_FACTOR, s),
    };

    let liq = bisect(lo, hi, LIQ_MAX_BISECT_ITER, |mid| {
        if equity_at(mid) < margin_at(mid) {
            BisectStep::NarrowDown
        } else {
            BisectStep::NarrowUp
        }
    });
    if equity_at(liq) >= margin_at(liq) * LIQ_SOLVENCY_TOLERANCE {
        None // no liquidation in range
    } else {
        Some(liq)
    }
}
