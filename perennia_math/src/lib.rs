use pyo3::prelude::*;

mod black_scholes;
mod everlasting;
mod margin;
mod pybind;
pub mod types;

// Native (non-PyO3) re-exports for downstream Rust callers and benchmarks.
pub use black_scholes::{
    bs_price as bs_price_native,
    bs_greeks as bs_greeks_native,
    implied_vol as implied_vol_native,
};
pub use everlasting::{
    everlasting_price as everlasting_price_native,
    everlasting_greeks as everlasting_greeks_native,
    everlasting_price_and_greeks as everlasting_price_and_greeks_native,
    funding_rate as funding_rate_native,
};
pub use margin::{
    compute_position_margin as compute_position_margin_native,
    compute_position_margin_batch as compute_position_margin_batch_native,
    compute_spread_margin as compute_spread_margin_native,
    liquidation_price as liquidation_price_native,
};
pub use margin::PositionMarginInput;

#[pyfunction]
fn kernel_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn perennia_math(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(kernel_version, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::bs_price, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::bs_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::implied_vol, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::everlasting_price, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::everlasting_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::everlasting_price_and_greeks, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::funding_rate, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::compute_position_margin, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::compute_position_margin_batch, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::compute_spread_margin, m)?)?;
    m.add_function(wrap_pyfunction!(pybind::liquidation_price, m)?)?;
    Ok(())
}
