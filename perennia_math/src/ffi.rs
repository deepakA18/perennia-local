//! Python FFI layer. Each kernel function is exposed as a `#[pyfunction]`;
//! the GIL is released across the call body via `py.allow_threads(...)`.
//! Returns are tuples — Python wrapper code reconstructs `core.types`
//! dataclasses.
//!
//! Python-facing signatures here are the crate's external API surface and
//! must remain byte-stable. Internal Rust callers should use the kernel
//! functions in `perennia_math::*` or `perennia_math::prelude::*` directly,
//! not this module.

use pyo3::prelude::*;

use crate::black_scholes as bs;
use crate::everlasting as ev;
use crate::margin as mg;
use crate::margin::PositionMarginInputs;
use crate::types::{Leg, MarginResult, OptionType, Side};

fn parse_option_type(s: &str) -> PyResult<OptionType> {
    match s {
        "call" | "CALL" | "Call" => Ok(OptionType::Call),
        "put" | "PUT" | "Put" => Ok(OptionType::Put),
        other => Err(pyo3::exceptions::PyValueError::new_err(
            format!("invalid option_type: {other:?}"),
        )),
    }
}

fn parse_side(s: &str) -> PyResult<Side> {
    match s {
        "long" | "LONG" | "Long" => Ok(Side::Long),
        "short" | "SHORT" | "Short" => Ok(Side::Short),
        other => Err(pyo3::exceptions::PyValueError::new_err(
            format!("invalid side: {other:?}"),
        )),
    }
}

#[pyfunction]
#[pyo3(signature = (s, k, t, sigma, r=0.0, option_type="call"))]
pub fn bs_price(py: Python<'_>, s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: &str) -> PyResult<f64> {
    let ot = parse_option_type(option_type)?;
    Ok(py.allow_threads(|| bs::bs_price(s, k, t, sigma, r, ot)))
}

#[pyfunction]
#[pyo3(signature = (s, k, t, sigma, r=0.0, option_type="call"))]
pub fn bs_greeks(py: Python<'_>, s: f64, k: f64, t: f64, sigma: f64, r: f64, option_type: &str) -> PyResult<(f64, f64, f64, f64, f64)> {
    let ot = parse_option_type(option_type)?;
    let g = py.allow_threads(|| bs::bs_greeks(s, k, t, sigma, r, ot));
    Ok(g.as_tuple())
}

#[pyfunction]
#[pyo3(signature = (price, s, k, t, r=0.0, option_type="call", initial_guess=0.5))]
pub fn implied_vol(py: Python<'_>, price: f64, s: f64, k: f64, t: f64, r: f64, option_type: &str, initial_guess: f64) -> PyResult<Option<f64>> {
    let ot = parse_option_type(option_type)?;
    Ok(py.allow_threads(|| bs::implied_vol(price, s, k, t, r, ot, initial_guess)))
}

#[pyfunction]
#[pyo3(signature = (s, k, sigma, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD, option_type="call", n_terms=50))]
pub fn everlasting_price(py: Python<'_>, s: f64, k: f64, sigma: f64, r: f64, f: f64, option_type: &str, n_terms: usize) -> PyResult<f64> {
    let ot = parse_option_type(option_type)?;
    Ok(py.allow_threads(|| ev::everlasting_price(s, k, sigma, r, f, ot, n_terms)))
}

#[pyfunction]
#[pyo3(signature = (s, k, sigma, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD, option_type="call", n_terms=50))]
pub fn everlasting_greeks(py: Python<'_>, s: f64, k: f64, sigma: f64, r: f64, f: f64, option_type: &str, n_terms: usize) -> PyResult<(f64, f64, f64, f64, f64)> {
    let ot = parse_option_type(option_type)?;
    let g = py.allow_threads(|| ev::everlasting_greeks(s, k, sigma, r, f, ot, n_terms));
    Ok(g.as_tuple())
}

#[pyfunction]
#[pyo3(signature = (s, k, sigma, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD, option_type="call", n_terms=50))]
pub fn everlasting_price_and_greeks(py: Python<'_>, s: f64, k: f64, sigma: f64, r: f64, f: f64, option_type: &str, n_terms: usize) -> PyResult<(f64, (f64, f64, f64, f64, f64))> {
    let ot = parse_option_type(option_type)?;
    let (p, g) = py.allow_threads(|| ev::everlasting_price_and_greeks(s, k, sigma, r, f, ot, n_terms));
    Ok((p, g.as_tuple()))
}

#[pyfunction]
#[pyo3(signature = (mark, s, k, option_type="call", max_rate_per_hour=0.005))]
pub fn funding_rate(py: Python<'_>, mark: f64, s: f64, k: f64, option_type: &str, max_rate_per_hour: f64) -> PyResult<f64> {
    let ot = parse_option_type(option_type)?;
    Ok(py.allow_threads(|| ev::funding_rate(mark, s, k, ot, max_rate_per_hour)))
}

#[pyfunction]
#[pyo3(signature = (s, k, sigma, size, option_type, is_long, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD, maintenance_pct=crate::constants::DEFAULT_MAINTENANCE_PCT))]
#[allow(clippy::similar_names, reason = "`side` (long/short) and `size` (position magnitude) are distinct domain concepts that happen to share a 3-letter prefix")]
pub fn compute_position_margin(py: Python<'_>, s: f64, k: f64, sigma: f64, size: f64, option_type: &str, is_long: bool, r: f64, f: f64, maintenance_pct: f64) -> PyResult<(f64, f64, String, bool, Option<f64>)> {
    let ot = parse_option_type(option_type)?;
    let side = if is_long { Side::Long } else { Side::Short };
    let m = py.allow_threads(|| mg::compute_position_margin(s, k, sigma, size, ot, side, r, f, maintenance_pct));
    Ok(m.into_tuple())
}

/// Batched form: `inputs` is a list of
/// `(s, k, sigma, size, option_type, is_long, r, f, maintenance_pct)`.
/// GIL is released once for the whole batch — much faster than N singular calls.
///
/// No `#[pyo3(signature = ...)]` here: this function takes a single positional
/// argument (`inputs`) and has no kwargs to default. The per-position defaults
/// live in the singular `compute_position_margin` wrapper.
#[pyfunction]
pub fn compute_position_margin_batch(
    py: Python<'_>,
    inputs: Vec<(f64, f64, f64, f64, String, bool, f64, f64, f64)>,
) -> PyResult<Vec<(f64, f64, String, bool, Option<f64>)>> {
    let parsed: PyResult<Vec<PositionMarginInputs>> = inputs.into_iter().map(|(s, k, sigma, size, ot_s, is_long, r, f, maintenance_pct)| {
        Ok(PositionMarginInputs {
            s, k, sigma, size,
            option_type: parse_option_type(&ot_s)?,
            side: if is_long { Side::Long } else { Side::Short },
            r, f, maintenance_pct,
        })
    }).collect();
    let parsed = parsed?;
    let results = py.allow_threads(|| mg::compute_position_margin_batch(&parsed));
    Ok(results.into_iter().map(MarginResult::into_tuple).collect())
}

#[pyfunction]
#[pyo3(signature = (s, sigma, legs, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD, maintenance_pct=crate::constants::DEFAULT_MAINTENANCE_PCT))]
pub fn compute_spread_margin(py: Python<'_>, s: f64, sigma: f64, legs: Vec<(f64, String, String, f64)>, r: f64, f: f64, maintenance_pct: f64) -> PyResult<(f64, f64, String, bool, Option<f64>)> {
    let parsed: PyResult<Vec<Leg>> = legs.into_iter().map(|(strike, ot, side, size)| {
        Ok(Leg {
            strike,
            option_type: parse_option_type(&ot)?,
            side: parse_side(&side)?,
            size,
        })
    }).collect();
    let parsed = parsed?;
    let m = py.allow_threads(|| mg::compute_spread_margin(s, sigma, &parsed, r, f, maintenance_pct));
    Ok(m.into_tuple())
}

#[pyfunction]
#[pyo3(signature = (s, k, sigma, size, option_type, is_long, equity, maintenance_pct=crate::constants::DEFAULT_MAINTENANCE_PCT, r=0.0, f=crate::constants::DEFAULT_FUNDING_PERIOD))]
#[allow(clippy::similar_names, reason = "`side` (long/short) and `size` (position magnitude) are distinct domain concepts that happen to share a 3-letter prefix")]
pub fn liquidation_price(py: Python<'_>, s: f64, k: f64, sigma: f64, size: f64, option_type: &str, is_long: bool, equity: f64, maintenance_pct: f64, r: f64, f: f64) -> PyResult<Option<f64>> {
    let ot = parse_option_type(option_type)?;
    let side = if is_long { Side::Long } else { Side::Short };
    Ok(py.allow_threads(|| mg::liquidation_price(s, k, sigma, size, ot, side, equity, maintenance_pct, r, f)))
}
