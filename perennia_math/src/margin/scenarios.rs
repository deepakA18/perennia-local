//! SPAN-style risk scenarios consumed by position and spread margin.
//!
//! The numeric values themselves live in `crate::constants` (single source
//! of truth). This module re-exports them under their semantic names and
//! defines the `vol_shock_valid` guard.

pub use crate::constants::{SPAN_SCENARIOS, SPOT_SHOCKS, VOL_SHOCKS, VOL_SHOCK_FLOOR};

/// Reject vol shocks below the floor — at extremely low vol, BS d1/d2
/// blow up and produce useless margin numbers.
#[inline]
pub(crate) fn vol_shock_valid(sigma_shocked: f64) -> bool {
    sigma_shocked > VOL_SHOCK_FLOOR
}
