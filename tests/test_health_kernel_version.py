"""Health endpoint reports which math kernel is active."""
import os
from types import SimpleNamespace

import pytest

# Skip the entire module if perennia_math wheel isn't installed.
# Without the wheel, PERENNIA_USE_RUST_MATH=1 still resolves to kernel="python"
# via the except-ImportError path — the "rust" assertion would fail spuriously.
pytest.importorskip("perennia_math", reason="perennia_math wheel not built; run `maturin develop --release -m perennia_math/Cargo.toml`")

from fastapi.testclient import TestClient


def _make_client(monkeypatch):
    """Return a TestClient with minimal app state stubbed out."""
    import engine.state as _state
    from api.main import app

    # Stub DB-backed position count so no DB connection is needed.
    monkeypatch.setattr(_state, "position_count", lambda *a, **kw: _async_return(0))

    # Stub app.state.components so the handler doesn't blow up.
    app.state.components = SimpleNamespace(
        hedge_engine=None,
        funding_engine=None,
        risk_engine=None,
    )
    return TestClient(app)


async def _async_return(val):
    return val


def test_health_includes_kernel_python_when_flag_off(monkeypatch):
    monkeypatch.delenv("PERENNIA_USE_RUST_MATH", raising=False)
    client = _make_client(monkeypatch)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body.get("kernel") == "python"


def test_health_includes_kernel_rust_when_flag_on(monkeypatch):
    monkeypatch.setenv("PERENNIA_USE_RUST_MATH", "1")
    client = _make_client(monkeypatch)
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body.get("kernel") == "rust"
    assert "kernel_version" in body
