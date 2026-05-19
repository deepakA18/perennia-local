//! Core value types: OptionType, Side, Greeks, MarginResult, Leg.
//! Pure data — no logic, no I/O, no state. Mirrors core/types.py.

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OptionType {
    Call,
    Put,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    Long,
    Short,
}

/// Identifies which scenario produced the worst loss in a margin computation.
///
/// Free-form strings would lose structure across the FFI boundary. This enum
/// keeps the inputs (spot/vol shocks, grid points) accessible to Rust callers
/// while the `Display` impl produces the legacy string forms that Python
/// callers receive through `ffi.rs` (which calls `.to_string()` in `into_tuple`).
#[derive(Clone, Debug, PartialEq)]
pub enum WorstScenario {
    /// Long position — initial margin is just the premium paid.
    PremiumPaid,
    /// Empty leg list — defined-risk degenerate case.
    Empty,
    /// SPAN-style shock grid identified the worst case.
    ShockGrid { spot_shock: f64, vol_mult: f64 },
    /// Spread sweep at a specific spot price identified the worst case.
    SpotPoint { spot: f64 },
    /// No scenario produced a loss (e.g., floor-only short position).
    None,
}

impl std::fmt::Display for WorstScenario {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::PremiumPaid => write!(f, "premium_paid"),
            Self::Empty => write!(f, "empty"),
            Self::ShockGrid { spot_shock, vol_mult } => {
                write!(f, "spot:{:+.0}%,vol:{:.1}x", spot_shock * 100.0, vol_mult)
            }
            Self::SpotPoint { spot } => write!(f, "spot=${spot:.0}"),
            Self::None => Ok(()),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Greeks {
    pub delta: f64,
    pub gamma: f64,
    pub theta: f64, // per HOUR (matches Python convention)
    pub vega: f64,
    pub rho: f64,
}

impl Greeks {
    #[inline]
    #[must_use]
    pub const fn zero() -> Self {
        Self { delta: 0.0, gamma: 0.0, theta: 0.0, vega: 0.0, rho: 0.0 }
    }

    #[inline]
    #[must_use]
    pub fn scaled(self, size: f64) -> Self {
        Self {
            delta: self.delta * size,
            gamma: self.gamma * size,
            theta: self.theta * size,
            vega: self.vega * size,
            rho: self.rho * size,
        }
    }

    /// Tuple form returned across the PyO3 boundary.
    /// Order matches core.types.Greeks dataclass field order.
    #[inline]
    #[must_use]
    pub fn as_tuple(self) -> (f64, f64, f64, f64, f64) {
        (self.delta, self.gamma, self.theta, self.vega, self.rho)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct MarginResult {
    pub initial_margin: f64,
    pub maintenance_margin: f64,
    pub worst_scenario: WorstScenario,
    pub is_defined_risk: bool,
    pub max_loss: Option<f64>,
}

impl MarginResult {
    /// Tuple form for PyO3 boundary. `worst_scenario` is stringified here so
    /// Python callers continue to receive the same string values they got
    /// before this enum existed.
    #[inline]
    #[must_use]
    pub fn into_tuple(self) -> (f64, f64, String, bool, Option<f64>) {
        (self.initial_margin, self.maintenance_margin, self.worst_scenario.to_string(), self.is_defined_risk, self.max_loss)
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Leg {
    pub strike: f64,
    pub option_type: OptionType,
    pub side: Side,
    pub size: f64,
}

impl Leg {
    #[inline]
    #[must_use]
    pub fn sign(self) -> f64 {
        match self.side {
            Side::Long => 1.0,
            Side::Short => -1.0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn greeks_zero_is_all_zero() {
        let g = Greeks::zero();
        assert_eq!(g.delta, 0.0);
        assert_eq!(g.gamma, 0.0);
        assert_eq!(g.theta, 0.0);
        assert_eq!(g.vega, 0.0);
        assert_eq!(g.rho, 0.0);
    }

    #[test]
    fn greeks_scaled_multiplies_each_component() {
        let g = Greeks { delta: 0.5, gamma: 0.01, theta: -0.002, vega: 0.1, rho: 0.0 };
        let s = g.scaled(2.0);
        assert_eq!(s.delta, 1.0);
        assert_eq!(s.gamma, 0.02);
        assert_eq!(s.theta, -0.004);
        assert_eq!(s.vega, 0.2);
        assert_eq!(s.rho, 0.0);
    }

    #[test]
    fn leg_sign_long_is_positive_short_is_negative() {
        let long_leg = Leg { strike: 100.0, option_type: OptionType::Call, side: Side::Long, size: 1.0 };
        let short_leg = Leg { strike: 100.0, option_type: OptionType::Call, side: Side::Short, size: 1.0 };
        assert_eq!(long_leg.sign(), 1.0);
        assert_eq!(short_leg.sign(), -1.0);
    }

    #[test]
    fn worst_scenario_display_matches_legacy_strings() {
        assert_eq!(WorstScenario::PremiumPaid.to_string(), "premium_paid");
        assert_eq!(WorstScenario::Empty.to_string(), "empty");
        assert_eq!(
            WorstScenario::ShockGrid { spot_shock: -0.30, vol_mult: 1.2 }.to_string(),
            "spot:-30%,vol:1.2x"
        );
        assert_eq!(
            WorstScenario::ShockGrid { spot_shock: 0.10, vol_mult: 0.8 }.to_string(),
            "spot:+10%,vol:0.8x"
        );
        assert_eq!(
            WorstScenario::SpotPoint { spot: 50000.0 }.to_string(),
            "spot=$50000"
        );
        assert_eq!(WorstScenario::None.to_string(), "");
    }
}
