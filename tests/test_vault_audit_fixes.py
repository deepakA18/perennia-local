"""Audit-fix tests for exchange/vault.py + the deposit idempotency
flow in api/routes/collateral.py + state.credit_verified_deposit_atomic.

  Item 1 — DB-backed deposit idempotency:
            * ProcessedDeposit table exists with tx_signature PK.
            * state.credit_verified_deposit_atomic uses session.begin
              + IntegrityError catch (single tx, idempotent retry).
            * collateral.py uses the new atomic helper, no longer relies
              on the in-memory _processed_tx_signatures set.

  Item 2 — SOLANA_RPC_URL must be set explicitly (no devnet default).
  Item 3 — USDP_MINT must be set explicitly (no any-token default).
  Item 5 — All Solana RPC clients use a timeout.
  Item 6 — Privy error doesn't leak response body to the frontend.

vault.py had zero test coverage before the audit. Most behavior tests
require mocking httpx.AsyncClient or solana-py — done where cheap, source
inspection where mocking is more brittle than the assertion.
"""

from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

import api.routes.collateral as collateral_route
import engine.state as state
import exchange.vault as vault
from db.models import ProcessedDeposit


# ── Item 1: ProcessedDeposit model + atomic credit ──


class TestProcessedDepositModel:
    def test_table_exists_with_tx_signature_pk(self):
        # Primary key on tx_signature is the idempotency mechanism.
        pk_cols = [c.name for c in ProcessedDeposit.__table__.primary_key]
        assert pk_cols == ["txSignature"], (
            f"ProcessedDeposit must use tx_signature as primary key. PK={pk_cols}"
        )

    def test_required_columns_present(self):
        cols = {c.name for c in ProcessedDeposit.__table__.columns}
        assert {"txSignature", "user", "amount", "mint", "createdAt"} <= cols

    def test_user_index_present(self):
        """For per-user queries (audit / reconciliation)."""
        idx_names = {idx.name for idx in ProcessedDeposit.__table__.indexes}
        assert "ProcessedDeposit_user_idx" in idx_names


class TestCreditVerifiedDepositAtomicSourceContract:
    """The atomic helper must use session.begin() + catch IntegrityError
    so a duplicate tx_signature returns False (idempotent) instead of
    crashing the route."""

    def test_function_exists_and_is_async(self):
        assert hasattr(state, "credit_verified_deposit_atomic")
        assert inspect.iscoroutinefunction(state.credit_verified_deposit_atomic)

    def test_signature_is_keyword_only(self):
        sig = inspect.signature(state.credit_verified_deposit_atomic)
        for name in ("tx_signature", "user", "amount", "mint", "sender"):
            param = sig.parameters[name]
            assert param.kind == inspect.Parameter.KEYWORD_ONLY

    def test_uses_explicit_session_begin(self):
        src = inspect.getsource(state.credit_verified_deposit_atomic)
        assert "session.begin()" in src, (
            "Atomic credit must wrap fields in an explicit transaction"
        )

    def test_catches_integrity_error_for_replay(self):
        """Duplicate tx_signature must return False (replay), not raise."""
        src = inspect.getsource(state.credit_verified_deposit_atomic)
        assert "IntegrityError" in src
        assert "return False" in src

    def test_credit_includes_account_state_version_bump(self):
        """Cash mutation must bump version — same invariant as
        apply_realized_pnl per the H1 audit fix."""
        src = inspect.getsource(state.credit_verified_deposit_atomic)
        assert "version=AccountState.version + 1" in src

    def test_inserts_processed_deposit_row(self):
        src = inspect.getsource(state.credit_verified_deposit_atomic)
        assert "ProcessedDeposit" in src
        assert "tx_signature=tx_signature" in src

    def test_logs_event_with_tx_signature(self):
        """Audit trail: AccountEvent must include the tx_signature in
        details so reconciliation can match on-chain → off-chain."""
        src = inspect.getsource(state.credit_verified_deposit_atomic)
        assert "AccountEvent" in src
        assert '"tx_signature"' in src or "'tx_signature'" in src


class TestCollateralRouteUsesAtomicHelper:
    """Source contract: the verify-deposit route must use the atomic
    helper, not the old in-memory set pattern."""

    def test_route_no_longer_reads_in_memory_set(self):
        src = inspect.getsource(collateral_route)
        # The variable should be gone.
        assert "_processed_tx_signatures: set[str] = set()" not in src
        # And the membership check on it should be gone too.
        assert "in _processed_tx_signatures" not in src
        assert "_processed_tx_signatures.add(" not in src

    def test_route_calls_atomic_helper(self):
        src = inspect.getsource(collateral_route)
        assert "credit_verified_deposit_atomic" in src

    def test_route_handles_already_processed_response(self):
        """Even with the new helper, the route must still return the
        already_processed response shape for replays — same UX as before."""
        src = inspect.getsource(collateral_route)
        assert '"already_processed": True' in src


# ── Items 2+3: required env vars ──


class TestRequiredEnvVars:
    def test_get_rpc_url_raises_when_unset(self, monkeypatch):
        monkeypatch.delenv("SOLANA_RPC_URL", raising=False)
        with pytest.raises(RuntimeError, match="SOLANA_RPC_URL"):
            vault._get_rpc_url()

    def test_get_rpc_url_returns_set_value(self, monkeypatch):
        monkeypatch.setenv("SOLANA_RPC_URL", "https://example.com")
        assert vault._get_rpc_url() == "https://example.com"

    def test_get_required_mint_raises_when_unset(self, monkeypatch):
        monkeypatch.delenv("USDP_MINT", raising=False)
        with pytest.raises(RuntimeError, match="USDP_MINT"):
            vault._get_required_mint()

    def test_get_required_mint_returns_set_value(self, monkeypatch):
        monkeypatch.setenv("USDP_MINT", "MintAddressXYZ")
        assert vault._get_required_mint() == "MintAddressXYZ"

    def test_no_default_devnet_url_anywhere(self):
        """Regression guard: the audit-removed devnet fallback must not
        return as a literal string in the module."""
        src = inspect.getsource(vault)
        assert "api.devnet.solana.com" not in src, (
            "vault.py must not contain a hardcoded devnet URL — "
            "SOLANA_RPC_URL is now required (audit fix)."
        )


# ── Item 5: RPC timeouts ──


class TestRpcTimeouts:
    """Every AsyncClient construction in vault.py must include a timeout.
    Without it, a slow RPC hangs the deposit-verify or withdrawal flow
    indefinitely."""

    def test_module_defines_rpc_timeout_constant(self):
        assert hasattr(vault, "RPC_TIMEOUT_SECONDS")
        assert vault.RPC_TIMEOUT_SECONDS > 0

    def test_every_async_client_uses_timeout(self):
        src = inspect.getsource(vault)
        # Count AsyncClient(...) calls — every one must include the timeout.
        async_client_calls = src.count("AsyncClient(")
        async_client_with_timeout = src.count(
            "AsyncClient(_get_rpc_url(), timeout=RPC_TIMEOUT_SECONDS)"
        )
        # The httpx.AsyncClient call inside _sign_and_send already has its
        # own timeout=30.0, so we count just the solana-py AsyncClient.
        solana_client_calls = src.count("AsyncClient(_get_rpc_url()")
        assert solana_client_calls == async_client_with_timeout, (
            f"All solana AsyncClient(...) calls must include "
            f"timeout=RPC_TIMEOUT_SECONDS. Got {solana_client_calls} "
            f"calls but only {async_client_with_timeout} with timeout."
        )


# ── Item 6: Privy error sanitization ──


class TestDeadCodeRemoved:
    """Item 7: ensure_agent_wallet_sol_balance was called from the
    withdrawal route but its result was logged-and-discarded — net
    effect was an extra RPC call per withdrawal that produced only a
    log line. Deleted alongside the unused MIN_AGENT_SOL constant.
    Out-of-band balance monitoring is the right place for SOL-low
    alerts; the natural on-chain failure path catches truly under-
    funded agents."""

    def test_ensure_agent_wallet_sol_balance_is_gone(self):
        assert not hasattr(vault, "ensure_agent_wallet_sol_balance"), (
            "ensure_agent_wallet_sol_balance was making an RPC call on "
            "every withdrawal then discarding the result — pure waste. "
            "Deleted in audit fix #7."
        )

    def test_min_agent_sol_constant_is_gone(self):
        assert not hasattr(vault, "MIN_AGENT_SOL")

    def test_collateral_route_does_not_import_sol_check(self):
        src = inspect.getsource(collateral_route)
        assert "ensure_agent_wallet_sol_balance" not in src, (
            "Withdrawal route should no longer import the deleted SOL "
            "balance check — relies on natural on-chain failure path."
        )


class TestPrivyErrorSanitization:
    """The Privy response body may contain internal IDs, wallet info,
    or auth context. Audit fix: log it server-side, but raise a generic
    message that doesn't leak through the route's error response to
    the frontend."""

    @pytest.mark.asyncio
    async def test_privy_failure_raises_without_body_in_message(
        self, monkeypatch,
    ):
        """Mock the httpx call so it returns a 500 with a body that
        contains a sensitive marker. Verify the raised exception's
        message does NOT contain that marker."""
        monkeypatch.setenv("PRIVY_APP_ID", "test-app")
        monkeypatch.setenv("PRIVY_APP_SECRET", "test-secret")
        # Required by _get_solana_caip2 inside _sign_and_send.
        monkeypatch.setenv("SOLANA_RPC_URL", "https://test.invalid/rpc")

        sensitive_marker = "PRIVY_INTERNAL_WALLET_ID_xyz789"

        class _FakeResponse:
            status_code = 500
            text = f"Internal error: {sensitive_marker}"

            def json(self):
                return {}

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def post(self, *args, **kwargs):
                return _FakeResponse()

        monkeypatch.setattr("exchange.vault.httpx.AsyncClient", _FakeAsyncClient)

        with pytest.raises(Exception) as exc_info:
            await vault._sign_and_send_solana_transaction(
                "wallet-id", "base64tx==",
            )

        msg = str(exc_info.value)
        assert sensitive_marker not in msg, (
            f"Privy response body leaked into exception: {msg!r}"
        )
        # But the status code should still be there for ops debugging.
        assert "500" in msg

    def test_source_logs_body_but_message_doesnt_include_body(self):
        """Belt-and-suspenders: check the source so a future refactor
        that puts {body} back into the raise gets caught by CI."""
        src = inspect.getsource(vault._sign_and_send_solana_transaction)
        # The error log MUST include the body (operator visibility).
        assert "logger.error" in src
        # But the raised Exception's message must NOT format the body in.
        # We allow `f"Withdrawal signing failed (HTTP {response.status_code})"`
        # but not any string that interpolates `body` into the message.
        # Find the raise expression.
        raise_idx = src.find("raise Exception(")
        assert raise_idx > 0
        raise_block = src[raise_idx:raise_idx + 200]
        assert "{body}" not in raise_block, (
            "Privy response body must not be interpolated into the "
            "raised exception message (audit fix: prevent leak to frontend)."
        )
