"""Test fixtures and shared helpers."""

import pytest


@pytest.fixture
def btc_spot() -> float:
    return 97000.0


@pytest.fixture
def btc_sigma() -> float:
    return 0.62


@pytest.fixture
def eth_spot() -> float:
    return 3500.0


@pytest.fixture
def eth_sigma() -> float:
    return 0.75
