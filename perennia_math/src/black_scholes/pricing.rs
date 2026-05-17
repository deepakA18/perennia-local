//! Black-Scholes closed-form pricing and Greeks.
//!
//! Conventions:
//!   S: spot price
//!   K: strike price
//!   T: time to expiry in years (T >= MIN_T)
//!   sigma: annualized volatility (>= MIN_SIGMA)
//!   r: risk-free rate (default 0 for crypto)
//!   theta returned PER HOUR

use crate::constants::{
    HOURS_PER_YEAR, MIN_SIGMA, MIN_T, RHO_PER_RATE_POINT, VEGA_PER_VOL_POINT,
};
use crate::math::{d1d2, norm_cdf, norm_pdf};
use crate::types::{Greeks, OptionType};

/// Returns `Some((price, greeks))` if the inputs hit a degenerate short-circuit
/// (zero spot/strike, expired option, or zero volatility); returns `None` if
/// the inputs are in the normal regime and the full Black-Scholes formula
/// should run.
///
/// Shared between `bs_price`, `bs_greeks`, and `bs_price_and_greeks` so the
/// short-circuit logic is defined exactly once.
#[inline]
pub(crate) fn degenerate_payoff(
    s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: OptionType,
) -> Option<(f64, Greeks)> {
    if s <= 0.0 || k <= 0.0 {
        return Some((0.0, Greeks::zero()));
    }
    if t < MIN_T {
        let price = match option_type {
            OptionType::Call => (s - k).max(0.0),
            OptionType::Put => (k - s).max(0.0),
        };
        let delta = match option_type {
            OptionType::Call => if s > k { 1.0 } else if s == k { 0.5 } else { 0.0 },
            OptionType::Put => if s < k { -1.0 } else if s == k { -0.5 } else { 0.0 },
        };
        return Some((price, Greeks { delta, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 }));
    }
    if sigma < MIN_SIGMA {
        let df = (-r * t).exp();
        let price = match option_type {
            OptionType::Call => (s - k * df).max(0.0),
            OptionType::Put => (k * df - s).max(0.0),
        };
        let delta = match option_type {
            OptionType::Call => if s > k { 1.0 } else if s == k { 0.5 } else { 0.0 },
            OptionType::Put => if s < k { -1.0 } else if s == k { -0.5 } else { 0.0 },
        };
        return Some((price, Greeks { delta, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 }));
    }
    None
}

#[inline]
#[must_use]
pub fn bs_price(s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: OptionType) -> f64 {
    if let Some((price, _)) = degenerate_payoff(s, k, t, sigma, r, option_type) {
        return price;
    }
    let (d1, d2, _) = d1d2(s, k, t, sigma, r);
    match option_type {
        OptionType::Call => s * norm_cdf(d1) - k * (-r * t).exp() * norm_cdf(d2),
        OptionType::Put => k * (-r * t).exp() * norm_cdf(-d2) - s * norm_cdf(-d1),
    }
}

#[inline]
#[must_use]
pub fn intrinsic(s: f64, k: f64, option_type: OptionType) -> f64 {
    match option_type {
        OptionType::Call => (s - k).max(0.0),
        OptionType::Put => (k - s).max(0.0),
    }
}

/// Compute all Greeks in one pass. Shares d1/d2 between price and greek
/// calculations — the Python reference recomputes redundantly.
#[inline]
#[must_use]
pub fn bs_greeks(s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: OptionType) -> Greeks {
    if let Some((_, greeks)) = degenerate_payoff(s, k, t, sigma, r, option_type) {
        return greeks;
    }

    let (d1, d2, sqrt_t) = d1d2(s, k, t, sigma, r);
    let pdf_d1 = norm_pdf(d1);
    let cdf_d1 = norm_cdf(d1);
    let cdf_d2 = norm_cdf(d2);
    let cdf_neg_d2 = norm_cdf(-d2);
    let df = (-r * t).exp();

    let gamma = pdf_d1 / (s * sigma * sqrt_t);
    let vega = s * pdf_d1 * sqrt_t * VEGA_PER_VOL_POINT; // per 0.01 vol

    let (delta, theta_annual, rho) = match option_type {
        OptionType::Call => {
            let delta = cdf_d1;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * k * df * cdf_d2;
            let rho = k * t * df * cdf_d2 * RHO_PER_RATE_POINT;
            (delta, theta_annual, rho)
        }
        OptionType::Put => {
            let delta = cdf_d1 - 1.0;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * k * df * cdf_neg_d2;
            let rho = -k * t * df * cdf_neg_d2 * RHO_PER_RATE_POINT;
            (delta, theta_annual, rho)
        }
    };

    Greeks {
        delta,
        gamma,
        theta: theta_annual / HOURS_PER_YEAR, // per hour
        vega,
        rho,
    }
}

/// Combined price + greeks in a single pass. Shares `d1`, `d2`, `sqrt_t`,
/// `pdf_d1`, `df`, and the relevant `norm_cdf` evaluations across both
/// outputs. Equivalent to `(bs_price(...), bs_greeks(...))` but ~30% fewer
/// FLOPs — avoids the redundant `d1d2`, `(-r*t).exp()`, and overlapping
/// `norm_cdf` calls. Operator order is replicated so results are
/// bit-identical to the two-call form on all inputs.
#[inline]
#[must_use]
pub fn bs_price_and_greeks(
    s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: OptionType,
) -> (f64, Greeks) {
    if let Some(result) = degenerate_payoff(s, k, t, sigma, r, option_type) {
        return result;
    }

    let (d1, d2, sqrt_t) = d1d2(s, k, t, sigma, r);
    let pdf_d1 = norm_pdf(d1);
    let df = (-r * t).exp();
    let gamma = pdf_d1 / (s * sigma * sqrt_t);
    let vega = s * pdf_d1 * sqrt_t * VEGA_PER_VOL_POINT;

    let (price, delta, theta_annual, rho) = match option_type {
        OptionType::Call => {
            let cdf_d1 = norm_cdf(d1);
            let cdf_d2 = norm_cdf(d2);
            let price = s * cdf_d1 - k * df * cdf_d2;
            let delta = cdf_d1;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * k * df * cdf_d2;
            let rho = k * t * df * cdf_d2 * RHO_PER_RATE_POINT;
            (price, delta, theta_annual, rho)
        }
        OptionType::Put => {
            // Compute both `cdf_d1` (for delta = cdf_d1 - 1.0, matching
            // bs_greeks) and `norm_cdf(-d1)` (for price, matching bs_price).
            // The mathematical identity `norm_cdf(-d1) == 1.0 - cdf_d1` does
            // not hold bit-exactly in f64; computing each form preserves
            // bit-equivalence with the two-call baseline.
            let cdf_d1 = norm_cdf(d1);
            let cdf_neg_d1 = norm_cdf(-d1);
            let cdf_neg_d2 = norm_cdf(-d2);
            let price = k * df * cdf_neg_d2 - s * cdf_neg_d1;
            let delta = cdf_d1 - 1.0;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * k * df * cdf_neg_d2;
            let rho = -k * t * df * cdf_neg_d2 * RHO_PER_RATE_POINT;
            (price, delta, theta_annual, rho)
        }
    };

    (price, Greeks {
        delta,
        gamma,
        theta: theta_annual / HOURS_PER_YEAR,
        vega,
        rho,
    })
}
