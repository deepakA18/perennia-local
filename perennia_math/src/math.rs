//! Shared mathematical primitives used across pricing modules.
//!
//! Only generic numerical helpers belong here:
//!   - `norm_pdf`, `norm_cdf` (standard normal density / CDF)
//!   - `d1d2` (Black-Scholes d1/d2 + sqrt(T) bundle)
//!
//! Anything domain-specific (pricing, greeks, margin, IV solving) lives in
//! its own module. Do not add business logic to this file.

use crate::constants::{INV_SQRT_2PI, SQRT_2};

#[inline]
pub(crate) fn norm_pdf(x: f64) -> f64 {
    INV_SQRT_2PI * (-0.5 * x * x).exp()
}

#[inline]
pub(crate) fn norm_cdf(x: f64) -> f64 {
    0.5 * (1.0 + libm::erf(x / SQRT_2))
}

/// Black-Scholes `d1`, `d2`, and `sqrt(T)` returned together.
/// Callers always need at least two of the three, so bundling avoids
/// recomputing `sqrt_t` per consumer.
#[inline]
pub(crate) fn d1d2(s: f64, k: f64, t: f64, sigma: f64, r: f64) -> (f64, f64, f64) {
    let sqrt_t = t.sqrt();
    let d1 = ((s / k).ln() + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t);
    let d2 = d1 - sigma * sqrt_t;
    (d1, d2, sqrt_t)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn norm_pdf_at_zero_is_inv_sqrt_2pi() {
        assert!((norm_pdf(0.0) - INV_SQRT_2PI).abs() < 1e-18);
    }

    #[test]
    fn norm_cdf_at_zero_is_half() {
        assert!((norm_cdf(0.0) - 0.5).abs() < 1e-15);
    }

    #[test]
    fn norm_cdf_symmetry() {
        let x = 1.234;
        assert!((norm_cdf(x) + norm_cdf(-x) - 1.0).abs() < 1e-15);
    }

    #[test]
    fn d1d2_relationship() {
        let (d1, d2, sqrt_t) = d1d2(100.0, 100.0, 0.25, 0.5, 0.0);
        assert!((d1 - d2 - 0.5 * sqrt_t).abs() < 1e-15);
    }
}
