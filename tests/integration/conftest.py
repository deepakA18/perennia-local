"""
Integration test fixtures.

These tests hit REAL infrastructure:
  - Pacifica testnet (test-api.pacifica.fi)
  - Solana devnet (api.devnet.solana.com)

Skip automatically unless explicitly enabled with RUN_INTEGRATION_TESTS=1.
Run with: uv run python3 -m pytest tests/integration/ -v -s
"""

from __future__ import annotations

import os

import pytest
from dotenv import load_dotenv

# load .env so tests pick up credentials
load_dotenv()


def pytest_collection_modifyitems(config, items):
    """Skip live integration tests unless explicitly enabled and configured."""
    pk = os.getenv("PACIFICA_PRIVATE_KEY", "")
    enabled = os.getenv("RUN_INTEGRATION_TESTS", "").lower() in {"1", "true", "yes"}
    if not pk or not enabled:
        reason = "RUN_INTEGRATION_TESTS=1 and PACIFICA_PRIVATE_KEY are required for live Pacifica tests"
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if item.nodeid.startswith("tests/integration/"):
                item.add_marker(skip)


@pytest.fixture(scope="session")
def master_private_key() -> str:
    pk = os.getenv("PACIFICA_PRIVATE_KEY", "")
    enabled = os.getenv("RUN_INTEGRATION_TESTS", "").lower() in {"1", "true", "yes"}
    if not pk or not enabled:
        pytest.skip("RUN_INTEGRATION_TESTS=1 and PACIFICA_PRIVATE_KEY are required")
    return pk


@pytest.fixture(scope="session")
def master_keypair(master_private_key: str):
    from exchange.signer import load_keypair
    return load_keypair(master_private_key)


@pytest.fixture(scope="session")
def master_pubkey(master_keypair) -> str:
    from exchange.signer import get_public_key
    return get_public_key(master_keypair)


@pytest.fixture(scope="session")
def agent_keypair():
    """Generate a fresh agent keypair for each test session."""
    from solders.keypair import Keypair
    return Keypair()


@pytest.fixture(scope="session")
def agent_pubkey(agent_keypair) -> str:
    return str(agent_keypair.pubkey())


@pytest.fixture(scope="session")
def builder_code() -> str:
    return os.getenv("BUILDER_CODE", "EVRLST")


@pytest.fixture(scope="session")
def base_url() -> str:
    return os.getenv("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")


@pytest.fixture(scope="session")
def ws_url() -> str:
    return os.getenv("PACIFICA_WS_URL", "wss://test-ws.pacifica.fi/ws")


@pytest.fixture(scope="session")
def solana_rpc_url() -> str:
    return os.getenv("SOLANA_RPC_URL", "https://api.devnet.solana.com")


@pytest.fixture
async def master_client(master_keypair, base_url):
    """Async Pacifica client signed by the master wallet.

    No builder_code in tests — builder codes must be registered with Pacifica
    (email ops@pacifica.fi). Orders work fine without one, just no fee attribution.
    """
    from exchange.client import PacificaClient
    async with PacificaClient(
        keypair=master_keypair,
        builder_code=None,
        base_url=base_url,
    ) as client:
        yield client


@pytest.fixture
async def agent_client(agent_keypair, master_pubkey, base_url):
    """Async Pacifica client signed by the agent wallet on behalf of master."""
    from exchange.client import PacificaClient
    async with PacificaClient(
        keypair=agent_keypair,
        builder_code=None,
        base_url=base_url,
        master_pubkey=master_pubkey,
    ) as client:
        yield client
