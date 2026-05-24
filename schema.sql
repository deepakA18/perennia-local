-- Perennia application schema (generated from db/models.py via SQLAlchemy metadata)
-- Dialect: PostgreSQL

CREATE TABLE "AccountEvent" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	"eventType" VARCHAR NOT NULL, 
	message VARCHAR NOT NULL, 
	amount FLOAT, 
	details JSONB DEFAULT '{}' NOT NULL, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX "AccountEvent_user_eventType_idx" ON "AccountEvent" ("user", "eventType");

CREATE TABLE "AccountState" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	"cashBalance" FLOAT NOT NULL, 
	equity FLOAT NOT NULL, 
	"initialMarginRequired" FLOAT NOT NULL, 
	"maintenanceMarginRequired" FLOAT NOT NULL, 
	"liquidationThreshold" FLOAT NOT NULL, 
	"marginState" VARCHAR NOT NULL, 
	"marginCallAt" TIMESTAMP WITHOUT TIME ZONE, 
	deficit FLOAT NOT NULL, 
	"liquidationInProgress" BOOLEAN NOT NULL, 
	"pendingLiquidation" BOOLEAN NOT NULL, 
	"pendingLiquidationReason" VARCHAR, 
	"lastEventAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	"updatedAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	version INTEGER NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE ("user")
);

CREATE TABLE "HedgeOrder" (
	id VARCHAR NOT NULL, 
	"positionId" VARCHAR NOT NULL, 
	symbol VARCHAR NOT NULL, 
	side VARCHAR NOT NULL, 
	amount FLOAT NOT NULL, 
	price FLOAT, 
	"orderType" VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	"pacificaOrderId" VARCHAR, 
	"fillPrice" FLOAT, 
	"fillAmount" FLOAT, 
	slippage FLOAT NOT NULL, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE "InsuranceDraw" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	amount FLOAT NOT NULL, 
	reason VARCHAR NOT NULL, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE "InsuranceFund" (
	id VARCHAR NOT NULL, 
	balance FLOAT NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE "OptionPosition" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	asset VARCHAR NOT NULL, 
	strike FLOAT NOT NULL, 
	"optionType" VARCHAR NOT NULL, 
	"isLong" BOOLEAN NOT NULL, 
	size FLOAT NOT NULL, 
	"entryMark" FLOAT NOT NULL, 
	"entrySpot" FLOAT NOT NULL, 
	"entryIv" FLOAT NOT NULL, 
	"currentMark" FLOAT NOT NULL, 
	"currentSpot" FLOAT NOT NULL, 
	"marginLocked" FLOAT NOT NULL, 
	"accumulatedFunding" FLOAT NOT NULL, 
	"lastFundingTs" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	delta FLOAT NOT NULL, 
	gamma FLOAT NOT NULL, 
	theta FLOAT NOT NULL, 
	vega FLOAT NOT NULL, 
	status VARCHAR NOT NULL, 
	"realizedPnl" FLOAT NOT NULL, 
	"openedAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	"closedAt" TIMESTAMP WITHOUT TIME ZONE, 
	version INTEGER NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX "OptionPosition_asset_status_idx" ON "OptionPosition" (asset, status);
CREATE INDEX "OptionPosition_user_status_idx" ON "OptionPosition" ("user", status);

CREATE TABLE "OptionsOrder" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	asset VARCHAR NOT NULL, 
	strike FLOAT NOT NULL, 
	"optionType" VARCHAR NOT NULL, 
	"isLong" BOOLEAN NOT NULL, 
	size FLOAT NOT NULL, 
	"filledSize" FLOAT NOT NULL, 
	"limitPrice" FLOAT, 
	"stopPrice" FLOAT, 
	"orderType" VARCHAR NOT NULL, 
	duration VARCHAR NOT NULL, 
	status VARCHAR NOT NULL, 
	"marginReserved" FLOAT NOT NULL, 
	"expiresAt" TIMESTAMP WITHOUT TIME ZONE, 
	"triggeredAt" TIMESTAMP WITHOUT TIME ZONE, 
	"lastError" VARCHAR, 
	"rejectionReason" VARCHAR, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	"updatedAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX "OptionsOrder_createdAt_idx" ON "OptionsOrder" ("createdAt");
CREATE INDEX "OptionsOrder_user_status_idx" ON "OptionsOrder" ("user", status);
CREATE INDEX "OptionsOrder_asset_status_idx" ON "OptionsOrder" (asset, status);

CREATE TABLE "ProcessedDeposit" (
	"txSignature" VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	amount FLOAT NOT NULL, 
	mint VARCHAR NOT NULL, 
	sender VARCHAR, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY ("txSignature")
);

CREATE INDEX "ProcessedDeposit_user_idx" ON "ProcessedDeposit" ("user");

CREATE TABLE "SocializedLossEvent" (
	id VARCHAR NOT NULL, 
	"user" VARCHAR NOT NULL, 
	amount FLOAT NOT NULL, 
	reason VARCHAR NOT NULL, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE "UserWalletMapping" (
	id VARCHAR NOT NULL, 
	"privyUserId" VARCHAR NOT NULL, 
	"masterWallet" VARCHAR NOT NULL, 
	"agentWallet" VARCHAR NOT NULL, 
	"agentWalletPrivyId" VARCHAR, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	"updatedAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE ("privyUserId"), 
	UNIQUE ("masterWallet"), 
	UNIQUE ("agentWallet"), 
	UNIQUE ("agentWalletPrivyId")
);

CREATE INDEX "UserWalletMapping_masterWallet_idx" ON "UserWalletMapping" ("masterWallet");
CREATE INDEX "UserWalletMapping_agentWallet_idx" ON "UserWalletMapping" ("agentWallet");

CREATE TABLE "FundingEvent" (
	id VARCHAR NOT NULL, 
	"positionId" VARCHAR NOT NULL, 
	asset VARCHAR NOT NULL, 
	strike FLOAT NOT NULL, 
	"optionType" VARCHAR NOT NULL, 
	"markTwap" FLOAT NOT NULL, 
	"spotAtSettlement" FLOAT NOT NULL, 
	payoff FLOAT NOT NULL, 
	"fundingRate" FLOAT NOT NULL, 
	payment FLOAT NOT NULL, 
	"settledAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY("positionId") REFERENCES "OptionPosition" (id)
);

CREATE INDEX "FundingEvent_positionId_idx" ON "FundingEvent" ("positionId");

CREATE TABLE "OrderFill" (
	id VARCHAR NOT NULL, 
	"orderId" VARCHAR NOT NULL, 
	"positionId" VARCHAR, 
	"fillSize" FLOAT NOT NULL, 
	"fillPrice" FLOAT NOT NULL, 
	"hedgeCost" FLOAT NOT NULL, 
	"createdAt" TIMESTAMP WITHOUT TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY("orderId") REFERENCES "OptionsOrder" (id)
);

CREATE INDEX "OrderFill_orderId_idx" ON "OrderFill" ("orderId");

