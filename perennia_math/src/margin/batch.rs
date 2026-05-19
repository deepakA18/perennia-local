//! Batched position-margin entry point.
//!
//! Dispatch is workload-size aware. Below `BATCH_PARALLEL_THRESHOLD` items,
//! outer rayon is skipped (task-dispatch overhead exceeds the per-position
//! benefit). At or above the threshold, both outer (per-item) and inner
//! (per-scenario) parallelism run together.

use crate::constants::BATCH_PARALLEL_THRESHOLD;
use crate::types::{MarginResult, OptionType, Side};
use rayon::prelude::*;

use super::position::compute_position_margin;

/// Per-position input record. Carries all arguments needed for one
/// `compute_position_margin` call so callers can hand a `&[PositionMarginInputs]`
/// to the kernel without unpacking.
#[derive(Clone, Copy, Debug)]
pub struct PositionMarginInputs {
    pub s: f64,
    pub k: f64,
    pub sigma: f64,
    pub size: f64,
    pub option_type: OptionType,
    pub side: Side,
    pub r: f64,
    pub f: f64,
    pub maintenance_pct: f64,
}

impl PositionMarginInputs {
    /// Compute margin for this single position using the public parallel
    /// [`compute_position_margin`] kernel. Convenience wrapper that mirrors
    /// [`BsInputs::price`](crate::black_scholes::BsInputs::price) and
    /// [`EverlastingInputs::price`](crate::everlasting::EverlastingInputs::price)
    /// — use this for single-position callers; use [`compute_position_margin_batch`]
    /// for vectored workloads.
    #[inline]
    #[must_use]
    pub fn margin(self) -> MarginResult {
        compute_position_margin(
            self.s, self.k, self.sigma, self.size, self.option_type, self.side,
            self.r, self.f, self.maintenance_pct,
        )
    }
}

/// Batched position margin. Dispatch is workload-size aware:
/// - Batches below [`BATCH_PARALLEL_THRESHOLD`] skip outer rayon entirely and
///   loop sequentially over [`compute_position_margin`] (each item still
///   gets inner SPAN parallelism). Avoids dispatch overhead for tiny batches.
/// - At or above the threshold, both outer (per-item) and inner (per-scenario)
///   levels run in parallel. Rayon's work-stealing handles the nesting and
///   load-balances irregular long/short item mixes better than outer-only
///   parallelism on this workload.
#[must_use]
pub fn compute_position_margin_batch(inputs: &[PositionMarginInputs]) -> Vec<MarginResult> {
    if inputs.len() < BATCH_PARALLEL_THRESHOLD {
        inputs.iter().map(|i| {
            compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.side, i.r, i.f, i.maintenance_pct)
        }).collect()
    } else {
        inputs.par_iter().map(|i| {
            compute_position_margin(i.s, i.k, i.sigma, i.size, i.option_type, i.side, i.r, i.f, i.maintenance_pct)
        }).collect()
    }
}
