"""
One-shot script: approve builder code for every user in the DB whose
agent wallet was created via Privy (i.e. agent != master).

Run once after deploying the builder-fee changes:
    uv run python scripts/approve_builder_code.py
"""

from __future__ import annotations

import asyncio
import os
import sys

from dotenv import load_dotenv

load_dotenv()

# Make project root importable
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from db.models import UserWalletMapping  # noqa: E402
from exchange.privy_signer import approve_builder_code_for_user  # noqa: E402

BUILDER_CODE = os.environ.get("BUILDER_CODE", "")
if not BUILDER_CODE:
    print("ERROR: BUILDER_CODE env var not set. Set it in .env (e.g., BUILDER_CODE=Pacifica for testnet).")
    sys.exit(1)
FEE_RATE     = os.environ.get("BUILDER_FEE_RATE", "0.0001")
API_URL      = os.environ.get("PACIFICA_API_URL", "https://test-api.pacifica.fi/api/v1")
DATABASE_URL = os.environ.get("DATABASE_URL", "")


async def main() -> None:
    if not DATABASE_URL:
        print("ERROR: DATABASE_URL not set")
        sys.exit(1)

    url = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url, echo=False)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        result = await session.execute(select(UserWalletMapping))
        users: list[UserWalletMapping] = list(result.scalars().all())

    await engine.dispose()

    print(f"Found {len(users)} user(s) in DB")

    eligible = [
        u for u in users
        if u.agent_wallet_privy_id and u.agent_wallet != u.master_wallet
    ]
    print(f"{len(eligible)} eligible for builder-code approval (have Privy agent wallet)\n")

    for u in eligible:
        print(f"  Approving for master={u.master_wallet[:12]}… agent={u.agent_wallet[:12]}…", end=" ", flush=True)
        ok = await approve_builder_code_for_user(
            agent_wallet_privy_id=u.agent_wallet_privy_id,
            agent_wallet_address=u.agent_wallet,
            master_wallet=u.master_wallet,
            builder_code=BUILDER_CODE,
            fee_rate=FEE_RATE,
            api_url=API_URL,
        )
        print("OK" if ok else "FAILED")

    print("\nDone. Re-run the curl check:")
    print('  curl "https://test-api.pacifica.fi/api/v1/account/builder_codes/approvals?account=<MASTER_WALLET>"')


if __name__ == "__main__":
    asyncio.run(main())
