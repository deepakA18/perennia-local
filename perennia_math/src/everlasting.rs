//! Everlasting options pricing. Mirrors core/everlasting.py.
//! V_∞ = Σ_{n=1}^{N} (1/2)^n · BS(T = n·f)

use crate::black_scholes::{bs_greeks, bs_price, bs_price_and_greeks, intrinsic};
use crate::constants::{
    DEFAULT_EVERLASTING_N_TERMS, DEFAULT_FUNDING_PERIOD, EVERLASTING_WEIGHTS,
    FUNDING_PERIODS_PER_DAY,
};
use crate::types::{Greeks, OptionType};

/// Everlasting-option input bundle for high-level entry points.
#[derive(Clone, Copy, Debug)]
pub struct EverlastingInputs {
    pub s: f64,
    pub k: f64,
    pub sigma: f64,
    pub r: f64,
    pub f: f64,
    pub option_type: OptionType,
    pub n_terms: usize,
}

impl EverlastingInputs {
    /// Construct with crate defaults applied to `f` (= `DEFAULT_FUNDING_PERIOD`,
    /// one hour) and `n_terms` (= `DEFAULT_EVERLASTING_N_TERMS`, 50 series terms).
    /// Use the struct literal `EverlastingInputs { … }` directly if you need
    /// to override either default.
    #[inline]
    #[must_use]
    pub fn with_defaults(
        s: f64, k: f64, sigma: f64, r: f64, option_type: OptionType,
    ) -> Self {
        Self {
            s, k, sigma, r,
            f: DEFAULT_FUNDING_PERIOD,
            option_type,
            n_terms: DEFAULT_EVERLASTING_N_TERMS,
        }
    }

    #[inline]
    #[must_use]
    pub fn price(self) -> f64 {
        everlasting_price(self.s, self.k, self.sigma, self.r, self.f, self.option_type, self.n_terms)
    }

    #[inline]
    #[must_use]
    pub fn greeks(self) -> Greeks {
        everlasting_greeks(self.s, self.k, self.sigma, self.r, self.f, self.option_type, self.n_terms)
    }

    #[inline]
    #[must_use]
    pub fn price_and_greeks(self) -> (f64, Greeks) {
        everlasting_price_and_greeks(self.s, self.k, self.sigma, self.r, self.f, self.option_type, self.n_terms)
    }
}

/// V_∞ = Σ_{n=1}^{N} (1/2)^n · BS(T = n·f)
#[inline]
#[must_use]
pub fn everlasting_price(
    s: f64,
    k: f64,
    sigma: f64,
    r: f64,
    f: f64,
    option_type: OptionType,
    n_terms: usize,
) -> f64 {
    let n = n_terms.min(DEFAULT_EVERLASTING_N_TERMS);
    let mut acc = 0.0;
    for (i, &weight) in EVERLASTING_WEIGHTS[..n].iter().enumerate() {
        #[allow(clippy::cast_precision_loss, reason = "i < DEFAULT_EVERLASTING_N_TERMS = 50")]
        let t = (i + 1) as f64 * f;
        acc += weight * bs_price(s, k, t, sigma, r, option_type);
    }
    acc
}

#[inline]
#[must_use]
pub fn everlasting_greeks(
    s: f64,
    k: f64,
    sigma: f64,
    r: f64,
    f: f64,
    option_type: OptionType,
    n_terms: usize,
) -> Greeks {
    let n = n_terms.min(DEFAULT_EVERLASTING_N_TERMS);
    let mut delta = 0.0; let mut gamma = 0.0; let mut theta = 0.0;
    let mut vega = 0.0; let mut rho = 0.0;
    for i in 0..n {
        let w = EVERLASTING_WEIGHTS[i];
        #[allow(clippy::cast_precision_loss, reason = "i < DEFAULT_EVERLASTING_N_TERMS = 50")]
        let t = (i + 1) as f64 * f;
        let g = bs_greeks(s, k, t, sigma, r, option_type);
        delta += w * g.delta;
        gamma += w * g.gamma;
        theta += w * g.theta;
        vega += w * g.vega;
        rho += w * g.rho;
    }
    Greeks { delta, gamma, theta, vega, rho }
}

/// Combined price + greeks in one pass. Each BS term is evaluated via
/// [`bs_price_and_greeks`], which shares `d1`, `d2`, `sqrt_t`, `pdf_d1`,
/// `df`, and overlapping `norm_cdf` calls between price and greeks — ~30%
/// fewer FLOPs per term vs calling `bs_price` and `bs_greeks` separately.
/// Bit-equivalent to the two-call form.
#[inline]
#[must_use]
pub fn everlasting_price_and_greeks(
    s: f64,
    k: f64,
    sigma: f64,
    r: f64,
    f: f64,
    option_type: OptionType,
    n_terms: usize,
) -> (f64, Greeks) {
    let n = n_terms.min(DEFAULT_EVERLASTING_N_TERMS);
    let mut price = 0.0;
    let mut delta = 0.0; let mut gamma = 0.0; let mut theta = 0.0;
    let mut vega = 0.0; let mut rho = 0.0;
    for i in 0..n {
        let w = EVERLASTING_WEIGHTS[i];
        #[allow(clippy::cast_precision_loss, reason = "i < DEFAULT_EVERLASTING_N_TERMS = 50")]
        let t = (i + 1) as f64 * f;
        let (p, g) = bs_price_and_greeks(s, k, t, sigma, r, option_type);
        price += w * p;
        delta += w * g.delta;
        gamma += w * g.gamma;
        theta += w * g.theta;
        vega += w * g.vega;
        rho += w * g.rho;
    }
    (price, Greeks { delta, gamma, theta, vega, rho })
}

/// Hourly funding rate. Cap is fraction-of-strike per hour
/// (e.g., 0.005 for 50 bps). Caller is responsible for reading the env var
/// MAX_FUNDING_RATE_BPS_PER_HOUR; this kernel function is pure.
#[inline]
#[must_use]
pub fn funding_rate(
    mark: f64,
    s: f64,
    k: f64,
    option_type: OptionType,
    max_rate_per_hour: f64,
) -> f64 {
    let payoff = intrinsic(s, k, option_type);
    let raw = (mark - payoff) / FUNDING_PERIODS_PER_DAY;
    let cap = max_rate_per_hour.max(0.0) * k;
    raw.clamp(-cap, cap)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn everlasting_price_atm_call_matches_python_reference() {
        let p = everlasting_price(50000.0, 50000.0, 0.6, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Call, DEFAULT_EVERLASTING_N_TERMS);
        let expected = 172.276_821_997_109_15_f64;
        assert!((p - expected).abs() < 1e-9, "got {p}, expected {expected}");
    }

    #[test]
    fn everlasting_price_otm_put_positive() {
        let p = everlasting_price(50000.0, 40000.0, 0.6, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Put, DEFAULT_EVERLASTING_N_TERMS);
        assert!(p > 0.0);
    }

    #[test]
    fn everlasting_price_and_greeks_atm_call_matches_python_reference() {
        let (p, g) = everlasting_price_and_greeks(
            50000.0, 50000.0, 0.6, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Call, DEFAULT_EVERLASTING_N_TERMS,
        );
        let exp_price = 172.276_821_997_109_15_f64;
        let exp_delta = 0.501_722_768_219_970_7_f64;
        assert!((p - exp_price).abs() < 1e-9, "price {p} vs {exp_price}");
        let delta = g.delta;
        assert!((delta - exp_delta).abs() < 1e-10, "delta {delta} vs {exp_delta}");
        assert!(g.gamma > 0.0);
        assert!(g.theta < 0.0);
        assert!(g.vega > 0.0);
    }

    #[test]
    fn everlasting_greeks_call_gamma_equals_put_gamma() {
        let s = 50000.0; let k = 49000.0; let sigma = 0.6;
        let g_call = everlasting_greeks(s, k, sigma, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Call, DEFAULT_EVERLASTING_N_TERMS);
        let g_put = everlasting_greeks(s, k, sigma, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Put, DEFAULT_EVERLASTING_N_TERMS);
        assert!((g_call.gamma - g_put.gamma).abs() < 1e-12);
        assert!((g_call.vega - g_put.vega).abs() < 1e-12);
    }

    #[test]
    fn funding_rate_atm_call_matches_python_reference() {
        // mark = price computed above; payoff_atm = 0; raw_rate = mark / 24
        // capped at 0.5% * K (default 50 bps).
        let mark = 172.276_821_997_109_15_f64;
        let s = 50000.0; let k = 50000.0;
        let fr = funding_rate(mark, s, k, OptionType::Call, 0.005);
        // raw_rate = 172.27.. / 24 ≈ 7.1782
        let raw = mark / 24.0;
        let cap = 0.005 * k; // 250
        let expected = raw.max(-cap).min(cap);
        assert!((fr - expected).abs() < 1e-12, "got {fr}, expected {expected}");
    }

    #[test]
    fn funding_rate_caps_at_max() {
        // huge mark — must cap at +max_rate * K
        let cap = 0.005 * 1000.0;
        let fr = funding_rate(1_000_000.0, 100.0, 1000.0, OptionType::Call, 0.005);
        assert!((fr - cap).abs() < 1e-12);
    }

    #[test]
    fn everlasting_inputs_struct_matches_positional() {
        let inputs = EverlastingInputs::with_defaults(
            50000.0, 50000.0, 0.6, 0.0, OptionType::Call,
        );
        let p_struct = inputs.price();
        let p_pos = everlasting_price(
            50000.0, 50000.0, 0.6, 0.0, DEFAULT_FUNDING_PERIOD, OptionType::Call,
            DEFAULT_EVERLASTING_N_TERMS,
        );
        assert_eq!(p_struct.to_bits(), p_pos.to_bits());
    }
}
