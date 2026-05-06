"""Add ProcessedDeposit table for atomic deposit-credit idempotency.

Revision ID: 20260506_0002
Revises: 20260415_0001
Create Date: 2026-05-06

Replaces an in-memory `_processed_tx_signatures` set that was vulnerable
to process restarts and multi-worker drift. Tx signatures are unique
per Solana transaction; the unique constraint on tx_signature serves as
the idempotency mechanism inside the atomic credit transaction.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "20260506_0002"
down_revision: Union[str, None] = "20260415_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "ProcessedDeposit" (
            "txSignature" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "amount" DOUBLE PRECISION NOT NULL,
            "mint" VARCHAR NOT NULL,
            "sender" VARCHAR,
            "createdAt" TIMESTAMP NOT NULL DEFAULT NOW(),
            PRIMARY KEY ("txSignature")
        )
        """
    )
    op.execute(
        'CREATE INDEX IF NOT EXISTS "ProcessedDeposit_user_idx" '
        'ON "ProcessedDeposit" ("user")'
    )


def downgrade() -> None:
    op.execute('DROP INDEX IF EXISTS "ProcessedDeposit_user_idx"')
    op.execute('DROP TABLE IF EXISTS "ProcessedDeposit"')
