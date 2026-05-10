# perennia_math

Rust math kernel for Perennia. Drop-in replacement for `core/black_scholes.py`,
`core/everlasting.py`, `core/margin.py` when `PERENNIA_USE_RUST_MATH=1` is set.

## Build

From repo root:

    maturin develop --release -m perennia_math/Cargo.toml

This installs the wheel into the active Python environment.

## Test

Rust:    cargo test --manifest-path perennia_math/Cargo.toml
Python:  pytest tests/test_rust_kernel_agreement.py
Bench:   cargo bench --manifest-path perennia_math/Cargo.toml
