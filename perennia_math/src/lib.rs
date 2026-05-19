use pyo3::prelude::*;

mod black_scholes;
pub mod constants;
mod everlasting;
mod ffi;
mod margin;
mod math;
pub mod prelude;
mod solver;
pub mod types;

// Native (non-PyO3) re-exports for downstream Rust callers and benchmarks.
pub use black_scholes::{bs_price, bs_greeks, bs_price_and_greeks, implied_vol, intrinsic, BsInputs};
pub use everlasting::{
    everlasting_price, everlasting_greeks, everlasting_price_and_greeks, funding_rate,
    EverlastingInputs,
};
pub use margin::{
    compute_position_margin, compute_position_margin_batch, compute_spread_margin,
    liquidation_price, PositionMarginInputs,
};
pub use types::{Greeks, Leg, MarginResult, OptionType, Side, WorstScenario};

#[pyfunction]
fn kernel_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn perennia_math(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(kernel_version, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::bs_price, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::bs_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::implied_vol, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::everlasting_price, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::everlasting_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::everlasting_price_and_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::funding_rate, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::compute_position_margin, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::compute_position_margin_batch, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::compute_spread_margin, m)?)?;
    m.add_function(wrap_pyfunction!(ffi::liquidation_price, m)?)?;
    Ok(())
}
