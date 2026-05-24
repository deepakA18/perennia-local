"""
Engine state — package façade.

The package is split into focused submodules:
- _enums: persistent-state enums
- _session: optimistic-lock primitives + async session helper
- positions: position CRUD
- orders: order CRUD + fill recording
- accounts: account lifecycle, equity, deposits, withdrawals, events, insurance
- market_ops: cross-position queries (funding, greeks, OI, stats)
- memory_cache: in-memory mark TWAP and perp position caches

All public names are re-exported here for backwards compatibility with
`from engine.state import X` and `from engine import state`.
"""

from __future__ import annotations

from engine.state._enums import (  # noqa: F401
    AccountMarginState,
    OptionsOrderStatus,
    PositionStatus,
)
from engine.state._session import (  # noqa: F401
    StaleStateError,
    _get_session,
    with_optimistic_retry,
)
from engine.state.accounts import (  # noqa: F401
    account_equity,
    apply_realized_pnl,
    credit_verified_deposit_atomic,
    deposit,
    ensure_account,
    get_account,
    get_account_events,
    get_account_if_exists,
    get_accounts_by_users,
    get_insurance_fund_balance,
    get_withdrawable,
    handle_liquidation_deficit_atomic,
    record_account_event,
    update_account_state_with_version,
    withdraw,
)
from engine.state.market_ops import (  # noqa: F401
    add_hedge_order,
    get_funding_history,
    get_oi_by_strike,
    get_open_position_assets,
    get_volume_24h_by_strike,
    net_delta,
    net_gamma,
    net_inventory_at_strike,
    net_vega,
    position_count,
    settle_funding_atomic,
    total_margin_locked,
    users_with_open_positions,
)
from engine.state.memory_cache import (  # noqa: F401
    clear_mark_samples,
    drop_position_samples,
    get_mark_samples,
    get_mark_twap,
    get_perp_position,
    mark_sample_stats,
    prune_all_mark_samples_before,
    record_mark_sample,
    update_perp_position,
)
from engine.state.orders import (  # noqa: F401
    cancel_order,
    create_order,
    get_expired_orders,
    get_open_orders,
    get_order,
    get_order_fills,
    get_orders,
    record_fill_and_update_order_atomic,
    total_order_margin_reserved,
    total_order_margin_reserved_by_users,
    update_order,
)
from engine.state.positions import (  # noqa: F401
    close_position_atomic_full,
    create_position_atomic,
    get_closed_positions,
    get_open_positions,
    get_position,
    partial_close_position_atomic,
    update_position_with_version,
)

# Private names — re-exported so test code can access them as state._name.
# `*`-import skips underscore names so we list them explicitly.
from engine.state.accounts import _equity_components  # noqa: F401
from engine.state.market_ops import _signed_greek_sum  # noqa: F401
from engine.state.memory_cache import _perp_positions  # noqa: F401

# Remove submodule attributes that `from engine.state.<sub> import ...`
# auto-binds on this package, so dir(engine.state) matches the pre-split
# public surface exactly. Submodules remain reachable via sys.modules.
del accounts, market_ops, memory_cache, orders, positions
