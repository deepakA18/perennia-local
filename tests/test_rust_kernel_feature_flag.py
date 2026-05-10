"""Verify PERENNIA_USE_RUST_MATH=1 swaps in the Rust kernel.

Discriminator: each core/* module sets `_USE_RUST` at module level when the
override block successfully imports perennia_math. Tests check that flag.
"""
import sys

import pytest

# Skip the entire module if perennia_math wheel isn't installed.
# Without the wheel, _USE_RUST will always be False even with the flag set,
# so the "flag_on_uses_rust" tests would fail spuriously.
pytest.importorskip("perennia_math", reason="perennia_math wheel not built; run `maturin develop --release -m perennia_math/Cargo.toml`")


@pytest.fixture(autouse=True)
def _isolate_modules():
    """Ensure each test sees a fresh module state."""
    _TARGETS = ("core.black_scholes", "core.everlasting", "core.margin")
    for m in list(sys.modules.keys()):
        if m.startswith(_TARGETS):
            del sys.modules[m]
    # Also remove cached submodule references from the core package so that
    # `from core import black_scholes` triggers a real re-import rather than
    # returning the package-level attribute set by a prior test.
    core_pkg = sys.modules.get("core")
    if core_pkg is not None:
        for attr in ("black_scholes", "everlasting", "margin"):
            try:
                delattr(core_pkg, attr)
            except AttributeError:
                pass
    yield


def test_flag_off_uses_python(monkeypatch):
    monkeypatch.delenv("PERENNIA_USE_RUST_MATH", raising=False)
    from core import black_scholes as bs
    assert getattr(bs, "_USE_RUST", False) is False


def test_flag_on_uses_rust(monkeypatch):
    monkeypatch.setenv("PERENNIA_USE_RUST_MATH", "1")
    from core import black_scholes as bs
    assert getattr(bs, "_USE_RUST", False) is True


def test_flag_on_everlasting_uses_rust(monkeypatch):
    monkeypatch.setenv("PERENNIA_USE_RUST_MATH", "1")
    from core import everlasting as ev
    assert getattr(ev, "_USE_RUST", False) is True


def test_flag_on_margin_uses_rust(monkeypatch):
    monkeypatch.setenv("PERENNIA_USE_RUST_MATH", "1")
    from core import margin as mg
    assert getattr(mg, "_USE_RUST", False) is True


def test_flag_on_margin_matches_python(monkeypatch):
    """When flag on, margin function returns numerically identical result."""
    from core.types import OptionType

    # First: flag off, get python value.
    monkeypatch.delenv("PERENNIA_USE_RUST_MATH", raising=False)
    for m in list(sys.modules.keys()):
        if m.startswith("core.margin"):
            del sys.modules[m]
    # Also clear cached attribute on parent package
    import core as _core_pkg
    if hasattr(_core_pkg, "margin"):
        delattr(_core_pkg, "margin")
    from core import margin as py_mg
    py_result = py_mg.compute_position_margin(50000, 50000, 0.6, 1, OptionType.CALL, False)

    # Second: flag on, get rust value.
    monkeypatch.setenv("PERENNIA_USE_RUST_MATH", "1")
    for m in list(sys.modules.keys()):
        if m.startswith(("core.margin", "core.black_scholes", "core.everlasting")):
            del sys.modules[m]
    if hasattr(_core_pkg, "margin"):
        delattr(_core_pkg, "margin")
    from core import margin as rust_mg
    rust_result = rust_mg.compute_position_margin(50000, 50000, 0.6, 1, OptionType.CALL, False)

    assert abs(py_result.initial_margin - rust_result.initial_margin) < 1e-8
    assert py_result.is_defined_risk == rust_result.is_defined_risk
