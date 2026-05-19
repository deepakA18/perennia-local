//! Implied volatility inversion. Newton-Raphson with bisection fallback.

use crate::constants::{
    IV_BISECT_FAIL_FACTOR, IV_BISECT_HI, IV_BISECT_LO, IV_MAX_BISECT_ITER,
    IV_MAX_NEWTON_ITER, IV_SIGMA_FLOOR, IV_SIGMA_MAX, IV_SIGMA_MIN,
    IV_SIGMA_SEED_FALLBACK, IV_TOL, IV_VEGA_FLOOR,
};
use crate::math::{d1d2, norm_pdf};
use crate::solver::{bisect, BisectStep};
use crate::types::OptionType;

use super::pricing::{bs_price, intrinsic};

/// Newton-Raphson IV inversion with bisection fallback. Mirrors core
/// implementation: returns None if price violates arbitrage bounds or
/// neither solver converges.
#[inline]
#[must_use]
pub fn implied_vol(
    price: f64,
    s: f64,
    k: f64,
    t: f64,
    r: f64,
    option_type: OptionType,
    initial_guess: f64,
) -> Option<f64> {
    if t <= 0.0 {
        return None;
    }
    let intr = intrinsic(s, k, option_type);
    if price <= intr {
        return None;
    }
    let df = (-r * t).exp();
    match option_type {
        OptionType::Call if price >= s => return None,
        OptionType::Put if price >= k * df => return None,
        _ => {}
    }

    let mut sigma = initial_guess;
    for _ in 0..IV_MAX_NEWTON_ITER {
        if sigma <= IV_SIGMA_FLOOR {
            sigma = IV_SIGMA_SEED_FALLBACK;
        }
        let bs_val = bs_price(s, k, t, sigma, r, option_type);
        let diff = bs_val - price;
        if diff.abs() < IV_TOL {
            return Some(sigma);
        }
        let (d1, _, sqrt_t) = d1d2(s, k, t, sigma, r);
        let raw_vega = s * norm_pdf(d1) * sqrt_t;
        if raw_vega < IV_VEGA_FLOOR {
            break;
        }
        sigma -= diff / raw_vega;
        sigma = sigma.clamp(IV_SIGMA_MIN, IV_SIGMA_MAX);
    }

    iv_bisection(price, s, k, t, r, option_type, IV_TOL)
}

fn iv_bisection(
    price: f64,
    s: f64,
    k: f64,
    t: f64,
    r: f64,
    option_type: OptionType,
    tol: f64,
) -> Option<f64> {
    let mut converged: Option<f64> = None;
    let final_mid = bisect(IV_BISECT_LO, IV_BISECT_HI, IV_MAX_BISECT_ITER, |mid| {
        let bs_val = bs_price(s, k, t, mid, r, option_type);
        let diff = bs_val - price;
        if diff.abs() < tol {
            converged = Some(mid);
            BisectStep::Done(mid)
        } else if bs_val > price {
            BisectStep::NarrowDown
        } else {
            BisectStep::NarrowUp
        }
    });

    if let Some(v) = converged {
        return Some(v);
    }

    let final_diff = (bs_price(s, k, t, final_mid, r, option_type) - price).abs();
    if final_diff > tol * IV_BISECT_FAIL_FACTOR {
        None
    } else {
        Some(final_mid)
    }
}
