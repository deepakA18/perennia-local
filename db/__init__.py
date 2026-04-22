"""
Database layer — SQLAlchemy 2.0 async models matching the Prisma schema.

Both the TS backend (Prisma) and Python backend (SQLAlchemy) share the same
PostgreSQL database during the parallel migration period.
"""

from db.models import (
    AccountEvent,
    AccountState,
    Base,
    FundingEvent,
    HedgeOrder,
    InsuranceDraw,
    InsuranceFund,
    OptionPosition,
    OptionsOrder,
    OrderFill,
    SocializedLossEvent,
    UserWalletMapping,
)
from db.session import close_engine, get_db, get_session_factory, init_engine

__all__ = [
    "Base",
    "AccountEvent",
    "AccountState",
    "FundingEvent",
    "HedgeOrder",
    "InsuranceDraw",
    "InsuranceFund",
    "OptionPosition",
    "OptionsOrder",
    "OrderFill",
    "SocializedLossEvent",
    "UserWalletMapping",
    "close_engine",
    "get_db",
    "get_session_factory",
    "init_engine",
]
