"""Initial SQLAlchemy schema baseline.

Revision ID: 20260415_0001
Revises:
Create Date: 2026-04-15
"""

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20260415_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "OptionPosition" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "asset" VARCHAR NOT NULL DEFAULT 'BTC',
            "strike" DOUBLE PRECISION NOT NULL,
            "optionType" VARCHAR NOT NULL,
            "isLong" BOOLEAN NOT NULL,
            "size" DOUBLE PRECISION NOT NULL,
            "entryMark" DOUBLE PRECISION NOT NULL,
            "entrySpot" DOUBLE PRECISION NOT NULL,
            "entryIv" DOUBLE PRECISION NOT NULL,
            "currentMark" DOUBLE PRECISION NOT NULL,
            "currentSpot" DOUBLE PRECISION NOT NULL,
            "marginLocked" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "accumulatedFunding" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "lastFundingTs" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "delta" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "gamma" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "theta" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "vega" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "status" VARCHAR NOT NULL DEFAULT 'open',
            "realizedPnl" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "openedAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "closedAt" TIMESTAMP WITHOUT TIME ZONE,
            "version" INTEGER NOT NULL DEFAULT 1,
            CONSTRAINT "OptionPosition_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "FundingEvent" (
            "id" VARCHAR NOT NULL,
            "positionId" VARCHAR NOT NULL,
            "asset" VARCHAR NOT NULL,
            "strike" DOUBLE PRECISION NOT NULL,
            "optionType" VARCHAR NOT NULL,
            "markTwap" DOUBLE PRECISION NOT NULL,
            "spotAtSettlement" DOUBLE PRECISION NOT NULL,
            "payoff" DOUBLE PRECISION NOT NULL,
            "fundingRate" DOUBLE PRECISION NOT NULL,
            "payment" DOUBLE PRECISION NOT NULL,
            "settledAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "FundingEvent_pkey" PRIMARY KEY ("id"),
            CONSTRAINT "FundingEvent_positionId_fkey"
                FOREIGN KEY ("positionId") REFERENCES "OptionPosition"("id")
                ON DELETE RESTRICT ON UPDATE CASCADE
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "OptionsOrder" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "asset" VARCHAR NOT NULL DEFAULT 'BTC',
            "strike" DOUBLE PRECISION NOT NULL,
            "optionType" VARCHAR NOT NULL,
            "isLong" BOOLEAN NOT NULL,
            "size" DOUBLE PRECISION NOT NULL,
            "filledSize" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "limitPrice" DOUBLE PRECISION,
            "stopPrice" DOUBLE PRECISION,
            "orderType" VARCHAR NOT NULL,
            "duration" VARCHAR NOT NULL DEFAULT 'GTC',
            "status" VARCHAR NOT NULL DEFAULT 'created',
            "marginReserved" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "expiresAt" TIMESTAMP WITHOUT TIME ZONE,
            "triggeredAt" TIMESTAMP WITHOUT TIME ZONE,
            "lastError" VARCHAR,
            "rejectionReason" VARCHAR,
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updatedAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "OptionsOrder_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "OrderFill" (
            "id" VARCHAR NOT NULL,
            "orderId" VARCHAR NOT NULL,
            "positionId" VARCHAR,
            "fillSize" DOUBLE PRECISION NOT NULL,
            "fillPrice" DOUBLE PRECISION NOT NULL,
            "hedgeCost" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "OrderFill_pkey" PRIMARY KEY ("id"),
            CONSTRAINT "OrderFill_orderId_fkey"
                FOREIGN KEY ("orderId") REFERENCES "OptionsOrder"("id")
                ON DELETE RESTRICT ON UPDATE CASCADE
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "HedgeOrder" (
            "id" VARCHAR NOT NULL,
            "positionId" VARCHAR NOT NULL DEFAULT '',
            "symbol" VARCHAR NOT NULL,
            "side" VARCHAR NOT NULL,
            "amount" DOUBLE PRECISION NOT NULL,
            "price" DOUBLE PRECISION,
            "orderType" VARCHAR NOT NULL DEFAULT 'market',
            "status" VARCHAR NOT NULL DEFAULT 'pending',
            "pacificaOrderId" VARCHAR,
            "fillPrice" DOUBLE PRECISION,
            "fillAmount" DOUBLE PRECISION,
            "slippage" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "HedgeOrder_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "AccountState" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "cashBalance" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "equity" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "initialMarginRequired" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "maintenanceMarginRequired" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "liquidationThreshold" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "marginState" VARCHAR NOT NULL DEFAULT 'normal',
            "marginCallAt" TIMESTAMP WITHOUT TIME ZONE,
            "deficit" DOUBLE PRECISION NOT NULL DEFAULT 0,
            "liquidationInProgress" BOOLEAN NOT NULL DEFAULT false,
            "pendingLiquidation" BOOLEAN NOT NULL DEFAULT false,
            "pendingLiquidationReason" VARCHAR,
            "lastEventAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updatedAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "version" INTEGER NOT NULL DEFAULT 1,
            CONSTRAINT "AccountState_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "AccountEvent" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "eventType" VARCHAR NOT NULL,
            "message" VARCHAR NOT NULL DEFAULT '',
            "amount" DOUBLE PRECISION,
            "details" JSONB NOT NULL DEFAULT '{}'::jsonb,
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "AccountEvent_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "InsuranceDraw" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "amount" DOUBLE PRECISION NOT NULL,
            "reason" VARCHAR NOT NULL DEFAULT 'liquidation_deficit',
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "InsuranceDraw_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "SocializedLossEvent" (
            "id" VARCHAR NOT NULL,
            "user" VARCHAR NOT NULL,
            "amount" DOUBLE PRECISION NOT NULL,
            "reason" VARCHAR NOT NULL DEFAULT 'insurance_exhausted',
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "SocializedLossEvent_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "InsuranceFund" (
            "id" VARCHAR NOT NULL DEFAULT 'singleton',
            "balance" DOUBLE PRECISION NOT NULL DEFAULT 100000,
            CONSTRAINT "InsuranceFund_pkey" PRIMARY KEY ("id")
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS "UserWalletMapping" (
            "id" VARCHAR NOT NULL,
            "privyUserId" VARCHAR NOT NULL,
            "masterWallet" VARCHAR NOT NULL,
            "agentWallet" VARCHAR NOT NULL,
            "agentWalletPrivyId" VARCHAR,
            "createdAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            "updatedAt" TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT "UserWalletMapping_pkey" PRIMARY KEY ("id")
        );
        """
    )

    op.execute('ALTER TABLE "OptionPosition" ADD COLUMN IF NOT EXISTS "version" INTEGER NOT NULL DEFAULT 1;')
    op.execute('ALTER TABLE "AccountState" ADD COLUMN IF NOT EXISTS "version" INTEGER NOT NULL DEFAULT 1;')

    op.execute('CREATE INDEX IF NOT EXISTS "OptionPosition_user_status_idx" ON "OptionPosition" ("user", "status");')
    op.execute('CREATE INDEX IF NOT EXISTS "OptionPosition_asset_status_idx" ON "OptionPosition" ("asset", "status");')
    op.execute('CREATE INDEX IF NOT EXISTS "FundingEvent_positionId_idx" ON "FundingEvent" ("positionId");')
    op.execute('CREATE INDEX IF NOT EXISTS "OptionsOrder_user_status_idx" ON "OptionsOrder" ("user", "status");')
    op.execute('CREATE INDEX IF NOT EXISTS "OptionsOrder_asset_status_idx" ON "OptionsOrder" ("asset", "status");')
    op.execute('CREATE INDEX IF NOT EXISTS "OptionsOrder_createdAt_idx" ON "OptionsOrder" ("createdAt");')
    op.execute('CREATE INDEX IF NOT EXISTS "OrderFill_orderId_idx" ON "OrderFill" ("orderId");')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS "AccountState_user_key" ON "AccountState" ("user");')
    op.execute('CREATE INDEX IF NOT EXISTS "AccountEvent_user_eventType_idx" ON "AccountEvent" ("user", "eventType");')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS "UserWalletMapping_privyUserId_key" ON "UserWalletMapping" ("privyUserId");')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS "UserWalletMapping_masterWallet_key" ON "UserWalletMapping" ("masterWallet");')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS "UserWalletMapping_agentWallet_key" ON "UserWalletMapping" ("agentWallet");')
    op.execute('CREATE UNIQUE INDEX IF NOT EXISTS "UserWalletMapping_agentWalletPrivyId_key" ON "UserWalletMapping" ("agentWalletPrivyId");')
    op.execute('CREATE INDEX IF NOT EXISTS "UserWalletMapping_masterWallet_idx" ON "UserWalletMapping" ("masterWallet");')
    op.execute('CREATE INDEX IF NOT EXISTS "UserWalletMapping_agentWallet_idx" ON "UserWalletMapping" ("agentWallet");')

    op.execute(
        """
        INSERT INTO "InsuranceFund" ("id", "balance")
        VALUES ('singleton', 100000)
        ON CONFLICT ("id") DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute('DROP TABLE IF EXISTS "UserWalletMapping";')
    op.execute('DROP TABLE IF EXISTS "InsuranceFund";')
    op.execute('DROP TABLE IF EXISTS "SocializedLossEvent";')
    op.execute('DROP TABLE IF EXISTS "InsuranceDraw";')
    op.execute('DROP TABLE IF EXISTS "AccountEvent";')
    op.execute('DROP TABLE IF EXISTS "AccountState";')
    op.execute('DROP TABLE IF EXISTS "HedgeOrder";')
    op.execute('DROP TABLE IF EXISTS "OrderFill";')
    op.execute('DROP TABLE IF EXISTS "OptionsOrder";')
    op.execute('DROP TABLE IF EXISTS "FundingEvent";')
    op.execute('DROP TABLE IF EXISTS "OptionPosition";')
