//! Tiny, internal numerical solver helpers.
//!
//! Deliberately not a generic root-finding framework. Just enough shared
//! code to keep `implied_vol` and `liquidation_price` from each carrying
//! their own bisection loop.

/// One-dimensional bisection. Returns the midpoint of `lo`/`hi` after
/// `max_iter` halvings. `f` is assumed monotone over `[lo, hi]`.
///
/// The caller's `step` closure receives the current midpoint and returns
/// the new bracket-narrowing verdict — this gives the caller full control
/// over the bracket-narrowing rule (early exit on residual, direction of
/// narrowing) without making the helper generic over a residual type.
#[inline]
pub(crate) fn bisect<F>(mut lo: f64, mut hi: f64, max_iter: usize, mut step: F) -> f64
where
    F: FnMut(f64) -> BisectStep,
{
    for _ in 0..max_iter {
        let mid = f64::midpoint(lo, hi);
        match step(mid) {
            BisectStep::Done(value) => return value,
            BisectStep::NarrowUp => lo = mid,
            BisectStep::NarrowDown => hi = mid,
        }
    }
    f64::midpoint(lo, hi)
}

/// Per-step verdict returned by the caller's bracket-narrowing closure.
pub(crate) enum BisectStep {
    /// Residual is acceptable — return `value` immediately as the answer.
    Done(f64),
    /// Solution is in the upper half of the current bracket; raise `lo`.
    NarrowUp,
    /// Solution is in the lower half of the current bracket; lower `hi`.
    NarrowDown,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bisect_finds_root_of_monotone_function() {
        // f(x) = x - 2.5; root at 2.5. Bracket [0, 5], 50 iters → tight.
        let root = bisect(0.0, 5.0, 50, |x| {
            let residual = x - 2.5;
            if residual.abs() < 1e-12 {
                BisectStep::Done(x)
            } else if residual < 0.0 {
                BisectStep::NarrowUp
            } else {
                BisectStep::NarrowDown
            }
        });
        assert!((root - 2.5).abs() < 1e-12, "bisect produced {root}");
    }

    #[test]
    fn bisect_returns_midpoint_when_iter_budget_exhausted() {
        // step closure that never returns Done — must still return a sensible
        // midpoint of the final bracket.
        let r = bisect(0.0, 1.0, 10, |_| BisectStep::NarrowDown);
        // 10 NarrowDown halvings: hi ends at 1/2^10 = 1/1024, midpoint ~1/2048.
        assert!(r > 0.0 && r < 1e-3, "bisect produced {r}");
    }
}
