//! Black-Scholes pricing. Mirrors core/black_scholes.py.
//! All functions are pure: no state, no I/O.
//! Conventions:
//!   S: spot price
//!   K: strike price
//!   T: time to expiry in years (T >= MIN_T)
//!   sigma: annualized volatility (>= MIN_SIGMA)
//!   r: risk-free rate (default 0 for crypto)
//!   theta returned PER HOUR

use crate::types::{Greeks, OptionType};

pub const MIN_SIGMA: f64 = 1e-6;
pub const MIN_T: f64 = 1e-12;

const INV_SQRT_2PI: f64 = 0.398_942_280_401_432_7;
const SQRT_2: f64 = 1.414_213_562_373_095_1;

#[inline]
pub(crate) fn norm_pdf(x: f64) -> f64 {
    INV_SQRT_2PI * (-0.5 * x * x).exp()
}

#[inline]
pub(crate) fn norm_cdf(x: f64) -> f64 {
    0.5 * (1.0 + libm::erf(x / SQRT_2))
}

#[inline]
pub(crate) fn d1d2(s: f64, k: f64, t: f64, sigma: f64, r: f64) -> (f64, f64, f64) {
    let sqrt_t = t.sqrt();
    let d1 = ((s / k).ln() + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t);
    let d2 = d1 - sigma * sqrt_t;
    (d1, d2, sqrt_t)
}

#[inline]
#[must_use]
pub fn bs_price(s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: OptionType) -> f64 {
    if s <= 0.0 || k <= 0.0 {
        return 0.0;
    }
    if t < MIN_T {
        return match option_type {
            OptionType::Call => (s - k).max(0.0),
            OptionType::Put => (k - s).max(0.0),
        };
    }
    if sigma < MIN_SIGMA {
        let df = (-r * t).exp();
        return match option_type {
            OptionType::Call => (s - k * df).max(0.0),
            OptionType::Put => (k * df - s).max(0.0),
        };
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
    if s <= 0.0 || k <= 0.0 {
        return Greeks::zero();
    }

    if t < MIN_T || sigma < MIN_SIGMA {
        // Step-function delta only; gamma/theta/vega/rho all zero.
        let delta = match option_type {
            OptionType::Call => {
                if s > k { 1.0 } else if s == k { 0.5 } else { 0.0 }
            }
            OptionType::Put => {
                if s < k { -1.0 } else if s == k { -0.5 } else { 0.0 }
            }
        };
        return Greeks { delta, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 };
    }

    let (d1, d2, sqrt_t) = d1d2(s, k, t, sigma, r);
    let pdf_d1 = norm_pdf(d1);
    let cdf_d1 = norm_cdf(d1);
    let cdf_d2 = norm_cdf(d2);
    let cdf_neg_d2 = norm_cdf(-d2);
    let df = (-r * t).exp();

    let gamma = pdf_d1 / (s * sigma * sqrt_t);
    let vega = s * pdf_d1 * sqrt_t * 0.01; // per 0.01 vol

    let (delta, theta_annual, rho) = match option_type {
        OptionType::Call => {
            let delta = cdf_d1;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * k * df * cdf_d2;
            let rho = k * t * df * cdf_d2 * 0.01;
            (delta, theta_annual, rho)
        }
        OptionType::Put => {
            let delta = cdf_d1 - 1.0;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * k * df * cdf_neg_d2;
            let rho = -k * t * df * cdf_neg_d2 * 0.01;
            (delta, theta_annual, rho)
        }
    };

    Greeks {
        delta,
        gamma,
        theta: theta_annual / 8760.0, // per hour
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
    if s <= 0.0 || k <= 0.0 {
        return (0.0, Greeks::zero());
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
        return (price, Greeks { delta, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 });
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
        return (price, Greeks { delta, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 });
    }

    let (d1, d2, sqrt_t) = d1d2(s, k, t, sigma, r);
    let pdf_d1 = norm_pdf(d1);
    let df = (-r * t).exp();
    let gamma = pdf_d1 / (s * sigma * sqrt_t);
    let vega = s * pdf_d1 * sqrt_t * 0.01;

    let (price, delta, theta_annual, rho) = match option_type {
        OptionType::Call => {
            let cdf_d1 = norm_cdf(d1);
            let cdf_d2 = norm_cdf(d2);
            let price = s * cdf_d1 - k * df * cdf_d2;
            let delta = cdf_d1;
            let theta_annual = -(s * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * k * df * cdf_d2;
            let rho = k * t * df * cdf_d2 * 0.01;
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
            let rho = -k * t * df * cdf_neg_d2 * 0.01;
            (price, delta, theta_annual, rho)
        }
    };

    (price, Greeks {
        delta,
        gamma,
        theta: theta_annual / 8760.0,
        vega,
        rho,
    })
}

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
    const TOL: f64 = 1e-8;
    const MAX_ITER: usize = 100;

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
    for _ in 0..MAX_ITER {
        if sigma <= 1e-10 {
            sigma = 0.001;
        }
        let bs_val = bs_price(s, k, t, sigma, r, option_type);
        let diff = bs_val - price;
        if diff.abs() < TOL {
            return Some(sigma);
        }
        let (d1, _, sqrt_t) = d1d2(s, k, t, sigma, r);
        let raw_vega = s * norm_pdf(d1) * sqrt_t;
        if raw_vega < 1e-12 {
            break;
        }
        sigma -= diff / raw_vega;
        sigma = sigma.clamp(1e-6, 10.0);
    }

    iv_bisection(price, s, k, t, r, option_type, TOL)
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
    let mut lo = 1e-4f64;
    let mut hi = 20.0f64;
    for _ in 0..200 {
        let mid = f64::midpoint(lo, hi);
        let bs_val = bs_price(s, k, t, mid, r, option_type);
        if (bs_val - price).abs() < tol {
            return Some(mid);
        }
        if bs_val > price {
            hi = mid;
        } else {
            lo = mid;
        }
    }
    let mid = f64::midpoint(lo, hi);
    let final_diff = (bs_price(s, k, t, mid, r, option_type) - price).abs();
    if final_diff > tol * 100.0 {
        None
    } else {
        Some(mid)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Reference values computed from core/black_scholes.py with these inputs.
    /// Generated via: uv run python -c "from core.black_scholes import bs_price;
    ///   from core.types import OptionType;
    ///   print(repr(bs_price(50000, 50000, 1/8760, 0.6, 0.0, OptionType.CALL)))"
    #[test]
    fn bs_price_atm_call_matches_python_reference() {
        // S=50000 K=50000 T=1/8760 (1 hour) sigma=0.6 r=0
        let p = bs_price(50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Call);
        let expected = 127.872_902_723_338_48_f64;
        assert!((p - expected).abs() < 1e-10, "got {p}, expected {expected}");
    }

    #[test]
    fn bs_price_zero_spot_returns_zero() {
        assert_eq!(bs_price(0.0, 100.0, 0.5, 0.5, 0.0, OptionType::Call), 0.0);
    }

    #[test]
    fn bs_price_t_below_min_returns_intrinsic() {
        // ITM call: max(S - K, 0)
        assert_eq!(bs_price(110.0, 100.0, 0.0, 0.5, 0.0, OptionType::Call), 10.0);
        // OTM put: max(K - S, 0)
        assert_eq!(bs_price(110.0, 100.0, 0.0, 0.5, 0.0, OptionType::Put), 0.0);
    }

    #[test]
    fn bs_price_zero_sigma_returns_deterministic_payoff() {
        // sigma below MIN_SIGMA: deterministic payoff using discount factor
        // r=0 so discount factor = 1
        assert_eq!(bs_price(110.0, 100.0, 0.5, 0.0, 0.0, OptionType::Call), 10.0);
        assert_eq!(bs_price(90.0, 100.0, 0.5, 0.0, 0.0, OptionType::Put), 10.0);
    }

    #[test]
    fn bs_price_put_call_parity() {
        // C - P = S - K * exp(-rT)
        let s = 100.0;
        let k = 95.0;
        let t = 0.25;
        let sigma = 0.4;
        let r = 0.0;
        let c = bs_price(s, k, t, sigma, r, OptionType::Call);
        let p = bs_price(s, k, t, sigma, r, OptionType::Put);
        let parity_lhs = c - p;
        let parity_rhs = s - k * (-r * t).exp();
        assert!((parity_lhs - parity_rhs).abs() < 1e-9, "parity violated: {parity_lhs} vs {parity_rhs}");
    }

    #[test]
    fn bs_greeks_atm_call_matches_python_reference() {
        // Reference values from core/black_scholes.py:
        // S=50000 K=50000 T=1/8760 sigma=0.6 r=0 type=CALL
        let g = bs_greeks(50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Call);
        let exp_delta = 0.501_278_729_027_233_4_f64;
        let exp_gamma = 0.001_244_625_324_082_939_8_f64;
        let exp_theta_per_hour = -63.936_232_401_520_9_f64;
        let exp_vega = 2.131_207_746_717_362_5_f64;
        let exp_rho = 0.028_465_825_968_765_218_f64;
        let Greeks { delta, gamma, theta, vega, rho } = g;
        assert!((delta - exp_delta).abs() < 1e-10, "delta: {delta} vs {exp_delta}");
        assert!((gamma - exp_gamma).abs() < 1e-12, "gamma: {gamma} vs {exp_gamma}");
        assert!((theta - exp_theta_per_hour).abs() < 1e-9, "theta: {theta} vs {exp_theta_per_hour}");
        assert!((vega - exp_vega).abs() < 1e-7, "vega: {vega} vs {exp_vega}");
        assert!((rho - exp_rho).abs() < 1e-12, "rho: {rho} vs {exp_rho}");
    }

    #[test]
    fn bs_greeks_zero_inputs_return_zero_greeks() {
        let g = bs_greeks(0.0, 100.0, 0.5, 0.5, 0.0, OptionType::Call);
        assert_eq!(g, Greeks::zero());
    }

    #[test]
    fn bs_gamma_call_equals_put() {
        let s = 100.0; let k = 95.0; let t = 0.25; let sigma = 0.4; let r = 0.0;
        let gc = bs_greeks(s, k, t, sigma, r, OptionType::Call);
        let gp = bs_greeks(s, k, t, sigma, r, OptionType::Put);
        assert!((gc.gamma - gp.gamma).abs() < 1e-12);
        assert!((gc.vega - gp.vega).abs() < 1e-12);
    }

    #[test]
    fn bs_price_and_greeks_matches_separate_calls_across_regimes() {
        // Exhaustive bit-equivalence check: the combined form must return
        // the same f64 bit pattern as calling bs_price + bs_greeks separately.
        // Covers normal regime, t<MIN_T (intrinsic), sigma<MIN_SIGMA, s=0, ATM,
        // both option types, with and without rates.
        let cases = [
            // normal regime
            (50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Call),
            (50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Put),
            (100.0, 95.0, 0.25, 0.4, 0.05, OptionType::Call),
            (100.0, 95.0, 0.25, 0.4, 0.05, OptionType::Put),
            (50000.0, 60000.0, 0.5, 0.8, 0.02, OptionType::Call),
            (50000.0, 40000.0, 0.5, 0.8, 0.02, OptionType::Put),
            // t < MIN_T → intrinsic path
            (110.0, 100.0, 0.0, 0.5, 0.0, OptionType::Call),
            (90.0, 100.0, 0.0, 0.5, 0.0, OptionType::Put),
            // sigma < MIN_SIGMA → deterministic-payoff path
            (110.0, 100.0, 0.5, 0.0, 0.0, OptionType::Call),
            (90.0, 100.0, 0.5, 0.0, 0.0, OptionType::Put),
            // degenerate inputs → zero
            (0.0, 100.0, 0.5, 0.5, 0.0, OptionType::Call),
            (100.0, 0.0, 0.5, 0.5, 0.0, OptionType::Put),
        ];
        for &(s, k, t, sigma, r, ot) in &cases {
            let inputs = (s, k, t, sigma, r, ot);
            let (p_combined, g_combined) = bs_price_and_greeks(s, k, t, sigma, r, ot);
            let p_sep = bs_price(s, k, t, sigma, r, ot);
            let g_sep = bs_greeks(s, k, t, sigma, r, ot);
            assert_eq!(p_combined.to_bits(), p_sep.to_bits(),
                "price bits differ for {inputs:?}: combined={p_combined} separate={p_sep}");
            assert_eq!(g_combined, g_sep,
                "greeks differ for {inputs:?}: combined={g_combined:?} separate={g_sep:?}");
        }
    }

    #[test]
    fn implied_vol_round_trip_atm_call() {
        // Price an option, then invert. Recovered sigma must match within tol.
        let s = 100.0; let k = 100.0; let t = 0.25; let sigma_true = 0.55; let r = 0.0;
        let price = bs_price(s, k, t, sigma_true, r, OptionType::Call);
        let recovered = implied_vol(price, s, k, t, r, OptionType::Call, 0.5).unwrap();
        assert!((recovered - sigma_true).abs() < 1e-7, "iv={recovered}, true={sigma_true}");
    }

    #[test]
    fn implied_vol_below_intrinsic_returns_none() {
        // Price strictly below intrinsic violates arbitrage; must return None.
        let r = implied_vol(5.0, 110.0, 100.0, 0.5, 0.0, OptionType::Call, 0.5);
        assert!(r.is_none());
    }

    #[test]
    fn implied_vol_above_upper_bound_returns_none() {
        // Call price >= S → no valid sigma.
        let r = implied_vol(100.0, 100.0, 100.0, 0.5, 0.0, OptionType::Call, 0.5);
        assert!(r.is_none());
    }
}
