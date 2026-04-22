"""
Builder code lifecycle management.

Handles:
  - User approval flow (frontend calls this during wallet connect)
  - Revocation
  - Approval checking
  - Fee rate updates
  - Builder trade history / leaderboard queries
"""

from __future__ import annotations

from typing import Any

from exchange.client import PacificaClient


class BuilderCodeManager:
    """
    Manages builder code interactions with Pacifica.

    The builder code is the protocol's revenue mechanism:
    every hedge order includes it → Pacifica charges 0.01% → fees collected at fee_address.
    """

    def __init__(
        self,
        client: PacificaClient,
        builder_code: str,
        fee_address: str | None = None,
        fee_rate: str = "0.0001",
    ):
        self.client = client
        self.builder_code = builder_code
        self.fee_address = fee_address
        self.fee_rate = fee_rate

    async def check_user_approved(self, user_account: str | None = None) -> bool:
        """Check if the current user has approved our builder code."""
        approvals = await self.client.get_builder_approvals()
        return any(a.builder_code == self.builder_code for a in approvals)

    async def request_approval(self, max_fee_rate: str | None = None) -> dict[str, Any]:
        """
        Approve builder code for the connected wallet.
        Must be called before any orders with builder_code will work.
        Uses the configured fee_rate as the max unless overridden.
        """
        return await self.client.approve_builder_code(
            builder_code=self.builder_code,
            max_fee_rate=max_fee_rate or self.fee_rate,
        )

    async def revoke(self) -> dict[str, Any]:
        """Revoke builder code authorization."""
        return await self.client.revoke_builder_code(self.builder_code)

    async def update_fee_rate(self, fee_rate: str | None = None) -> dict[str, Any]:
        """Update the fee rate charged by this builder code (default: 0.01%)."""
        return await self.client.update_builder_fee_rate(
            builder_code=self.builder_code,
            fee_rate=fee_rate or self.fee_rate,
        )

    async def set_fee_recipient(self, fee_address: str | None = None) -> dict[str, Any]:
        """Set the wallet address that collects builder fees."""
        address = fee_address or self.fee_address
        if not address:
            raise ValueError("No fee recipient address configured")
        return await self.client.set_builder_fee_recipient(
            builder_code=self.builder_code,
            fee_recipient=address,
        )

    async def get_trade_history(self) -> list[dict[str, Any]]:
        """Get all trades executed with our builder code."""
        fills = await self.client.get_builder_trades(self.builder_code)
        return [
            {
                "trade_id": f.trade_id,
                "symbol": f.symbol,
                "side": f.side.value,
                "price": f.price,
                "amount": f.amount,
                "fee": f.fee,
                "timestamp": f.timestamp,
            }
            for f in fills
        ]
