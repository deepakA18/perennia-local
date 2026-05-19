//! Black-Scholes pricing, Greeks, and implied volatility inversion.
//!
//! Public API:
//!   - `bs_price`, `bs_greeks`, `bs_price_and_greeks`, `intrinsic` — closed-form pricing
//!   - `implied_vol` — Newton-Raphson + bisection-fallback IV inversion
//!
//! The combined `bs_price_and_greeks` shares `d1`, `d2`, `sqrt_t`, `pdf_d1`,
//! `df`, and overlapping `norm_cdf` calls between the price and Greeks
//! outputs — ~30% fewer FLOPs than calling `bs_price` + `bs_greeks`
//! separately. Bit-equivalent to the two-call form on all inputs.
//!
//! All functions are pure: no state, no I/O. `Send` + `Sync`.

mod implied_vol;
mod pricing;

pub use implied_vol::implied_vol;
pub use pricing::{bs_greeks, bs_price, bs_price_and_greeks, intrinsic};

// Internal access for sibling modules (everlasting consumes these via the
// public surface, so this is currently consumed only by the tests below).
#[cfg(test)]
pub(crate) use pricing::degenerate_payoff;

use crate::types::{Greeks, OptionType};

/// Black-Scholes input bundle. Replaces 6-positional `f64` arg lists at
/// high-level entry points. Low-level positional kernels (`bs_price`,
/// `bs_greeks`, `bs_price_and_greeks`) remain available for hot-loop callers.
#[derive(Clone, Copy, Debug)]
pub struct BsInputs {
    pub s: f64,
    pub k: f64,
    pub t: f64,
    pub sigma: f64,
    pub r: f64,
    pub option_type: OptionType,
}

impl BsInputs {
    #[inline]
    #[must_use]
    pub fn price(self) -> f64 {
        pricing::bs_price(self.s, self.k, self.t, self.sigma, self.r, self.option_type)
    }

    #[inline]
    #[must_use]
    pub fn greeks(self) -> Greeks {
        pricing::bs_greeks(self.s, self.k, self.t, self.sigma, self.r, self.option_type)
    }

    #[inline]
    #[must_use]
    pub fn price_and_greeks(self) -> (f64, Greeks) {
        pricing::bs_price_and_greeks(self.s, self.k, self.t, self.sigma, self.r, self.option_type)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Greeks, OptionType};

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

    #[test]
    fn degenerate_payoff_returns_some_for_short_circuit_inputs() {
        // zero spot
        assert!(degenerate_payoff(0.0, 100.0, 0.5, 0.5, 0.0, OptionType::Call).is_some());
        // zero strike
        assert!(degenerate_payoff(100.0, 0.0, 0.5, 0.5, 0.0, OptionType::Put).is_some());
        // expired
        assert!(degenerate_payoff(100.0, 100.0, 0.0, 0.5, 0.0, OptionType::Call).is_some());
        // zero vol
        assert!(degenerate_payoff(100.0, 100.0, 0.5, 0.0, 0.0, OptionType::Call).is_some());
    }

    #[test]
    fn degenerate_payoff_returns_none_for_normal_inputs() {
        assert!(degenerate_payoff(100.0, 100.0, 0.25, 0.4, 0.05, OptionType::Call).is_none());
    }

    #[test]
    fn bs_inputs_struct_matches_positional() {
        let inputs = BsInputs {
            s: 50000.0,
            k: 50000.0,
            t: 1.0 / 8760.0,
            sigma: 0.6,
            r: 0.0,
            option_type: OptionType::Call,
        };
        let p_struct = inputs.price();
        let p_pos = bs_price(50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Call);
        assert_eq!(p_struct.to_bits(), p_pos.to_bits());

        let g_struct = inputs.greeks();
        let g_pos = bs_greeks(50000.0, 50000.0, 1.0 / 8760.0, 0.6, 0.0, OptionType::Call);
        assert_eq!(g_struct, g_pos);
    }

    #[test]
    fn bs_inputs_price_and_greeks_struct_matches_positional() {
        let inputs = BsInputs {
            s: 100.0, k: 95.0, t: 0.25, sigma: 0.4, r: 0.05,
            option_type: OptionType::Put,
        };
        let (p_struct, g_struct) = inputs.price_and_greeks();
        let (p_pos, g_pos) = bs_price_and_greeks(100.0, 95.0, 0.25, 0.4, 0.05, OptionType::Put);
        assert_eq!(p_struct.to_bits(), p_pos.to_bits());
        assert_eq!(g_struct, g_pos);
    }
}
