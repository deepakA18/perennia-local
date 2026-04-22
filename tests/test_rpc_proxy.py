"""Tests for the Solana RPC proxy endpoint."""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)


def _rpc_body(method: str, params: list | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}


class TestRpcProxy:
    """POST /api/rpc"""

    def test_allowed_method_forwards_to_solana(self):
        """getBalance is allowlisted and should be proxied."""
        mock_rpc_response = {"jsonrpc": "2.0", "id": 1, "result": {"value": 1000000000}}

        with patch("api.routes.rpc.forward_rpc", new_callable=AsyncMock) as mock_forward:
            mock_forward.return_value = mock_rpc_response
            resp = client.post("/api/rpc", json=_rpc_body("getBalance", ["11111111111111111111111111111111"]))

        assert resp.status_code == 200
        assert resp.json() == mock_rpc_response
        mock_forward.assert_called_once()

    def test_disallowed_method_returns_400(self):
        """Methods not in the allowlist should be rejected."""
        resp = client.post("/api/rpc", json=_rpc_body("getProgramAccounts", []))
        assert resp.status_code == 400
        assert "not allowed" in resp.json()["detail"].lower()

    def test_missing_method_returns_422(self):
        """Request with no method field should fail validation."""
        resp = client.post("/api/rpc", json={"jsonrpc": "2.0", "id": 1})
        assert resp.status_code == 422

    def test_all_required_methods_allowed(self):
        """Every method the frontend needs must be in the allowlist."""
        required = [
            "getBalance",
            "getTokenAccountsByOwner",
            "getLatestBlockhash",
            "getRecentBlockhash",
            "sendTransaction",
            "confirmTransaction",
            "getSignatureStatuses",
            "getBlockHeight",
        ]
        with patch("api.routes.rpc.forward_rpc", new_callable=AsyncMock) as mock_forward:
            mock_forward.return_value = {"jsonrpc": "2.0", "id": 1, "result": {}}
            for method in required:
                resp = client.post("/api/rpc", json=_rpc_body(method))
                assert resp.status_code == 200, f"{method} should be allowed but got {resp.status_code}"
