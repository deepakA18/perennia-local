"""
FastAPI application — main entry point.

Port of backend/src/index.ts.
Lifespan: startup -> init DB, connect Pacifica WS, start loops
          shutdown -> close connections, dispose engine
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request, WebSocket  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

import engine.state as state  # noqa: E402
from api import events_subscriber as events_subscriber_module  # noqa: E402
from api import snapshot as snapshot_module  # noqa: E402
from api import ws as ws_module  # noqa: E402
from api.auth import AuthError  # noqa: E402
from api.deps import Components, _bootstrap_public_spots, get_components  # noqa: E402
from api.lib.config import get_settings  # noqa: E402
from api.lib.errors import report_error  # noqa: E402
from api.lib.rate_limit import FixedWindowRateLimiter  # noqa: E402
from api.routes import (  # noqa: E402
    auth,
    collateral,
    funding,
    invite,
    market,
    options,
    positions,
    rpc,
    strategies,
)
from db.redis_client import close_redis, init_redis  # noqa: E402
from db.session import close_engine, init_engine  # noqa: E402
from engine.maintenance_engine import run_maintenance_loop  # noqa: E402
from exchange.constants import DATA_REST_URL  # noqa: E402

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

SHUTDOWN_TIMEOUT_S = 10


def _safe_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


def _pick_price(payload: Any) -> float | None:
    if isinstance(payload, (int, float, str)):
        return _safe_float(payload)
    if isinstance(payload, dict):
        for key in (
            "price",
            "last",
            "last_price",
            "mark_price",
            "mid_price",
            "oracle_price",
            "mark",
            "mid",
            "oracle",
            "p",  # Pacifica trade price
        ):
            price = _safe_float(payload.get(key))
            if price is not None:
                return price
    if isinstance(payload, list) and payload:
        return _pick_price(payload[0])
    return None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown lifecycle."""
    settings = get_settings()
    logger.info("Starting Perennia Python backend...")

    # Initialize database engine
    init_engine(settings.DATABASE_URL)

    # Initialize Redis (optional — app continues if unreachable)
    await init_redis(settings.REDIS_URL)

    if settings.DB_AUTO_CREATE:
        # Local/dev convenience mode. Production should run Alembic migrations.
        from sqlalchemy.ext.asyncio import create_async_engine as _cae

        from db.models import Base
        _url = settings.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
        _connect_args: dict[str, Any] = {}
        if "sslmode=require" in _url:
            _url = _url.replace("?sslmode=require", "").replace("&sslmode=require", "")
            import ssl as _ssl

            _ssl_ctx = _ssl.create_default_context()
            _ssl_ctx.check_hostname = False
            _ssl_ctx.verify_mode = _ssl.CERT_NONE
            _connect_args["ssl"] = _ssl_ctx

        _eng = _cae(_url, connect_args=_connect_args)
        async with _eng.begin() as _conn:
            await _conn.run_sync(Base.metadata.create_all)
            # Seed the InsuranceFund singleton — risk loop reads it every
            # tick. The Alembic migration seeds this row, but create_all
            # only builds tables, so dev DBs would otherwise crash on
            # startup. Idempotent: ON CONFLICT preserves any existing
            # balance from prior runs.
            from sqlalchemy import text as _text
            await _conn.execute(_text(
                'INSERT INTO "InsuranceFund" (id, balance) '
                "VALUES ('singleton', 100000) "
                'ON CONFLICT (id) DO NOTHING'
            ))
        await _eng.dispose()
        logger.info("Database engine initialized, tables verified (DB_AUTO_CREATE=true)")
    else:
        logger.info("Database engine initialized (DB_AUTO_CREATE=false, expecting Alembic migrations)")

    comp = get_components()
    app.state.components = comp

    # One-time startup: approve builder code + register fee recipient for the
    # PROTOCOL's own Pacifica account (all hedge orders use PACIFICA_PRIVATE_KEY).
    # Skipped when no builder code is configured (e.g., testnet — Pacifica
    # testnet has no registered codes; orders without builder_code work fine).
    _builder_code = settings.BUILDER_CODE
    if comp.exchange_client and _builder_code:
        _fee_rate     = settings.BUILDER_FEE_RATE
        _fee_address  = settings.BUILDER_FEE_ADDRESS
        try:
            await comp.exchange_client.approve_builder_code(
                builder_code=_builder_code,
                max_fee_rate=_fee_rate,
            )
            logger.info("Builder code '%s' approved for protocol account (fee_rate=%s)", _builder_code, _fee_rate)
        except Exception as _e:
            logger.warning("Builder code approval failed (non-fatal): %s", _e)
        if _fee_address:
            try:
                await comp.exchange_client.set_builder_fee_recipient(
                    builder_code=_builder_code,
                    fee_recipient=_fee_address,
                )
                logger.info("Builder fee recipient set: %s", _fee_address[:8])
            except Exception as _e:
                logger.warning("Builder fee recipient registration failed (non-fatal): %s", _e)
    elif comp.exchange_client:
        logger.info("Builder code not configured for this network — skipping startup approval")

    tasks: list[asyncio.Task[Any]] = []
    last_exchange_update: dict[str, float] = {}

    if comp.enable_background_tasks and comp.ws_feed:
        async def _on_market(channel: str, data: Any) -> None:
            now = time.time()

            # Pacifica trades feed — channel is "trades", data is a list of
            # trade dicts each tagged with "s" (symbol) and "p" (price).
            if channel == "trades" or channel.startswith("trades."):
                entries: list[dict[str, Any]] = []
                if isinstance(data, list):
                    entries = [x for x in data if isinstance(x, dict)]
                elif isinstance(data, dict):
                    entries = [data]
                for item in entries:
                    symbol = str(
                        item.get("symbol") or item.get("s") or item.get("asset") or ""
                    ).upper()
                    if not symbol and channel.startswith("trades."):
                        symbol = channel.split(".", 1)[1].upper()
                    if not symbol:
                        continue
                    base_symbol = symbol.split("-")[0].split("/")[0]
                    price = _pick_price(item)
                    if price is not None:
                        comp.update_spot(base_symbol, price)
                        last_exchange_update[base_symbol] = now
                return

            # prices (snapshot/update for multiple symbols)
            if channel == "prices":
                entries: list[dict[str, Any]] = []
                if isinstance(data, list):
                    entries = [x for x in data if isinstance(x, dict)]
                elif isinstance(data, dict):
                    # supports wrapped and direct payloads
                    wrapped = data.get("data")
                    if isinstance(wrapped, list):
                        entries = [x for x in wrapped if isinstance(x, dict)]
                    elif isinstance(wrapped, dict):
                        entries = [
                            {"symbol": k, **v} if isinstance(v, dict) else {"symbol": k, "price": v}
                            for k, v in wrapped.items()
                        ]
                    elif "symbol" in data:
                        entries = [data]

                for item in entries:
                    symbol = str(item.get("symbol") or item.get("asset") or "").upper()
                    if not symbol:
                        continue
                    # normalize pairs like SOL-USDC -> SOL
                    base_symbol = symbol.split("-")[0].split("/")[0]
                    price = _pick_price(item)
                    if price is None:
                        continue
                    comp.update_spot(base_symbol, price)
                    last_exchange_update[base_symbol] = now

        comp.ws_feed.on("trades", _on_market)
        comp.ws_feed.on("prices", _on_market)
        tasks.append(asyncio.create_task(comp.ws_feed.connect()))

    # Private-channel WS for the protocol's trading account. Streams
    # account_positions snapshots that update _perp_positions in real
    # time, replacing the post-fill local update + REST sync pattern.
    # Constructed in deps.py only when the exchange client was loaded
    # successfully (private key available).
    if comp.enable_background_tasks and comp.account_ws:
        tasks.append(asyncio.create_task(comp.account_ws.connect()))

    if comp.enable_background_tasks:
        tasks.append(asyncio.create_task(_rest_price_poll_loop(comp, last_exchange_update)))
        tasks.append(asyncio.create_task(_stale_price_watcher_loop(comp, last_exchange_update)))
        tasks.append(asyncio.create_task(_funding_loop(comp)))
        tasks.append(asyncio.create_task(_hedge_loop(comp)))
        tasks.append(asyncio.create_task(_risk_loop(comp)))
        tasks.append(asyncio.create_task(_order_eval_loop(comp)))
        tasks.append(asyncio.create_task(ws_module.start_broadcast_loop(comp)))
        tasks.append(asyncio.create_task(_external_vol_loop(comp)))
        tasks.append(asyncio.create_task(_maintenance_loop()))
        tasks.append(asyncio.create_task(snapshot_module.start_snapshot_loop(comp)))
        tasks.append(asyncio.create_task(events_subscriber_module.start_event_subscriber(comp)))

    if tasks:
        logger.info("Protocol running. Background tasks started: %s", len(tasks))
    else:
        logger.info("Protocol running. Background tasks disabled.")

    yield

    # Shutdown with timeout
    logger.info("Shutting down...")
    for task in tasks:
        task.cancel()
    if comp.exchange_client:
        await comp.exchange_client.close()
    if comp.ws_feed:
        await comp.ws_feed.disconnect()
    if comp.account_ws:
        await comp.account_ws.disconnect()
    await close_engine()
    await close_redis()
    logger.info("Shutdown complete.")


# ── Background loops (ported from TS components.ts) ──

async def _rest_price_poll_loop(comp: Components, last_exchange_update: dict[str, float]) -> None:
    """Periodic Pacifica REST /info/prices poll — robust backup for the WS feed.

    The WS feed is the primary price source, but if it disconnects silently the
    cache goes stale and the stale-price watcher arms a halt. This loop keeps
    the spot cache honest by pulling fresh prices on a fixed cadence regardless
    of WS state, ideally clearing the halt before it triggers.
    """
    api_url = comp.data_api_url or os.environ.get("PACIFICA_DATA_API_URL", DATA_REST_URL)
    try:
        interval = max(1.0, float(os.environ.get("PACIFICA_REST_POLL_SEC", "15")))
    except ValueError:
        interval = 15.0
    logger.info("REST price poll loop started: %s every %.1fs", api_url, interval)

    last_ok = True
    while True:
        try:
            prices = await asyncio.to_thread(
                _bootstrap_public_spots, api_url, comp.active_symbols
            )
        except Exception as exc:
            prices = {}
            if last_ok:
                logger.warning("REST price poll failed: %s", exc)
            last_ok = False
        else:
            if prices:
                now = time.time()
                for symbol, price in prices.items():
                    comp.update_spot(symbol, price)
                    last_exchange_update[symbol] = now
                if not last_ok:
                    logger.info("REST price poll recovered: %s", prices)
                last_ok = True
            elif last_ok:
                logger.warning("REST price poll returned no prices for %s", comp.active_symbols)
                last_ok = False
        await asyncio.sleep(interval)


def _detect_stale_assets(
    last_exchange_update: dict[str, float],
    now: float,
    threshold: float,
) -> list[str]:
    """Return symbols whose last update is older than `threshold` seconds.

    Pure function — used by the stale-price watcher loop. Boundary is strict:
    elapsed exactly == threshold is NOT stale.
    """
    return [
        sym for sym, last in last_exchange_update.items()
        if now - last > threshold
    ]


async def _stale_price_watcher_loop(
    comp: Components,
    last_exchange_update: dict[str, float],
) -> None:
    """Detect stale price feed and trigger STALE_DATA halt.

    Replaces the pre-mainnet GBM simulator that used to write random-walk
    fake prices into the spot cache when the exchange went silent. When any
    tracked asset's last update is older than the threshold, this loop
    re-arms RiskEngine's stale-data halt; the halt auto-clears `cooldown`
    seconds after the last re-arm (debounces feed flapping).
    """
    try:
        threshold = float(os.environ.get("STALE_PRICE_THRESHOLD_SEC", "60"))
    except ValueError:
        threshold = 60.0
    try:
        cooldown = float(os.environ.get("STALE_PRICE_HALT_COOLDOWN_SEC", "5"))
    except ValueError:
        cooldown = 5.0
    interval = 5.0  # check cadence — same as the deleted simulator

    if comp.risk_engine is None:
        logger.warning("Stale-price watcher disabled: risk_engine is None")
        return

    was_stale = False
    while True:
        try:
            now = time.time()
            # Snapshot first — last_exchange_update is mutated by WS/REST loops.
            updates_snapshot = dict(last_exchange_update)
            stale_assets = _detect_stale_assets(updates_snapshot, now, threshold)

            if stale_assets:
                comp.risk_engine.arm_stale_data_halt(cooldown=cooldown)
                if not was_stale:
                    logger.error(
                        "STALE_DATA halt triggered: assets=%s threshold=%.1fs",
                        stale_assets, threshold,
                    )
                was_stale = True
            else:
                if was_stale:
                    logger.info(
                        "Stale data cleared; STALE_DATA halt will lift within %.1fs",
                        cooldown,
                    )
                was_stale = False
        except Exception as exc:
            report_error(exc, component="stale-price-watcher", operation="check")
        await asyncio.sleep(interval)


async def _funding_loop(comp: Components) -> None:
    """Hourly funding settlement."""
    if comp.funding_engine is None:
        return
    while True:
        wait = comp.funding_engine.seconds_until_next_settlement
        if wait > 0:
            await asyncio.sleep(min(wait, 60.0))
            continue
        if comp.risk_engine is not None and comp.risk_engine.is_halted:
            # Defer settlement: stale or volatile data corrupts TWAP-based rate.
            await asyncio.sleep(60.0)
            continue
        try:
            spot_prices = comp.get_spot_prices()
            events = await comp.funding_engine.settle_all(spot_prices)
            if events:
                logger.info("Funding settled: %s positions", len(events))
        except Exception as exc:
            report_error(exc, component="funding-engine", operation="settle_all")
        await asyncio.sleep(60.0)


async def _hedge_loop(comp: Components) -> None:
    """Continuous delta hedge monitoring (every 1s).

    Was 5s — tightened in audit fix 4b. Combined with the inline unwind
    in OptionsBook.close_position (4a), this drops the worst-case
    unhedged window from ~7.5s to ~2s for general drift events and
    ~500ms for close events. HedgeConfig.min_interval_seconds (default
    2.0) still throttles per-symbol firing, so the loop running 5x more
    often doesn't directly produce 5x more Pacifica orders — it just
    detects drift sooner.
    """
    while True:
        try:
            if comp.hedge_engine is None or comp.risk_engine is None or comp.risk_engine.is_halted:
                await asyncio.sleep(1.0)
                continue
            assets = await state.get_open_position_assets()
            for asset in assets:
                await comp.hedge_engine.check_and_rebalance(asset)
        except Exception as exc:
            report_error(exc, component="hedge-engine", operation="check_and_rebalance")
        await asyncio.sleep(1.0)


async def _risk_loop(comp: Components) -> None:
    """Combined mark + risk loop (every 5s) — ported from TS Bug #9 fix."""
    if comp.options_book is None or comp.risk_engine is None:
        return
    while True:
        try:
            if comp.risk_engine.is_halted:
                # Skip mark/risk computation while halted (stale data or vol spike).
                # Liquidations defer until halt clears.
                await asyncio.sleep(5.0)
                continue

            spot_prices = comp.get_spot_prices()
            if not spot_prices:
                await asyncio.sleep(5.0)
                continue

            # 1. Update marks
            await comp.options_book.update_marks(spot_prices)

            # 2. Record funding mark samples
            await _record_funding_marks(comp, spot_prices)

            # 3. Check vol spike
            _update_vol_halt_state(comp)

            # 4. Risk checks (immediately after fresh marks)
            events = await comp.risk_engine.check_all(spot_prices)
            if events:
                logger.warning("Risk events: %s", [e.alert.value for e in events])

            # 4a. Fund-health re-evaluation. Drives dynamic risk-limit
            # scaling — must run after refresh_account_state inside
            # check_all so total_margin_locked reflects this tick.
            await comp.risk_engine.update_fund_health_state()

            # 4b. Surface stale external-IV assets so operators see them
            # in /risk/summary without log scraping.
            comp.risk_engine.update_stale_external_state(
                comp.get_stale_external_vol_assets(),
            )

            # 5. Execute pending liquidations
            users = await state.users_with_open_positions()
            for user in users:
                account = await state.get_account(user)
                if not account or not account.pending_liquidation:
                    continue
                if comp.order_engine:
                    await comp.order_engine.cancel_all_for_user(user)
                await comp.risk_engine.refresh_account_state(user, spot_prices)
            await comp.options_book.process_pending_liquidations(spot_prices)

        except Exception as exc:
            report_error(exc, component="mark+risk", operation="update_marks+check_all")
        await asyncio.sleep(5.0)


async def _order_eval_loop(comp: Components) -> None:
    """Drive resting / triggered / expired order transitions.

    Without this, GTC limit orders that aren't immediately marketable
    rest forever, stop and stop-limit orders never trigger when their
    price is reached, and Day orders never expire at the boundary.
    Cadence is independent of the 5s mark loop so trigger / fill
    latency is bounded by the spot tick + 2s — close to what traders
    expect from a limit/stop on a real exchange.
    """
    if comp.order_engine is None:
        return
    while True:
        try:
            if not comp.risk_engine.is_halted:
                # Limit orders that became marketable since last tick.
                await comp.order_engine.evaluate_open_orders()
                # Stop / stop-limit triggers.
                await comp.order_engine.evaluate_stop_orders()
            # Expirations run regardless of halt state — the boundary
            # passes whether trading is open or not.
            await comp.order_engine.expire_orders()
        except Exception as exc:
            report_error(exc, component="order-engine", operation="evaluate+expire")
        await asyncio.sleep(2.0)


async def _record_funding_marks(comp: Components, spot_prices: dict[str, float]) -> None:
    """Record mark samples for all open positions so funding settles on live TWAP."""
    if comp.funding_engine is None:
        return
    positions = await state.get_open_positions()
    for pos in positions:
        spot = spot_prices.get(pos.asset)
        if not spot or spot <= 0:
            continue
        sigma = comp._get_vol_surface(pos.asset).get_vol(pos.strike, spot) if comp.vol_surface else (pos.entry_iv or 0.60)
        await comp.funding_engine.record_mark(pos.id, pos.asset, pos.strike, pos.option_type, spot, sigma)


async def _external_vol_loop(comp: Components) -> None:
    """Fetch Deribit ATM IV every 30s to anchor our vol surface (Paradex-style)."""
    try:
        from exchange.deribit_vol import fetch_deribit_iv
    except ImportError:
        logger.warning("[external_vol] exchange.deribit_vol not available — skipping external IV")
        return

    while True:
        for asset in ("BTC", "ETH"):
            try:
                ext = await fetch_deribit_iv(asset)
                if ext and ext.atm_iv > 0:
                    surface = comp._get_vol_surface(asset)
                    surface.update_external_iv(
                        atm_iv=ext.atm_iv,
                        surface=ext.surface if ext.surface else None,
                    )
            except Exception as exc:
                logger.debug("[external_vol] %s fetch failed: %s", asset, exc)
        await asyncio.sleep(30.0)


async def _maintenance_loop() -> None:
    """Background maintenance: prune event tables, trim mark-sample buffers."""
    try:
        await run_maintenance_loop()
    except Exception as exc:
        report_error(exc, component="maintenance-engine", operation="run_maintenance_loop")


def _update_vol_halt_state(comp: Components) -> None:
    if comp.risk_engine is None:
        return
    for symbol in comp.active_symbols:
        realized_5m = comp.get_recent_realized_vol(symbol)
        if realized_5m is None:
            continue
        surface = comp._vol_surfaces.get(symbol)
        base_vol = surface.base_vol if surface and surface.is_ready else 0.60
        comp.risk_engine.check_vol_spike(realized_5m, base_vol)


# ── App factory ──

def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="Perennia — Everlasting Options Protocol",
        version="0.2.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ALLOWED_ORIGINS.split(",") if settings.CORS_ALLOWED_ORIGINS != "*" else ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Rate limiter middleware
    rate_limiter = FixedWindowRateLimiter(
        window_ms=settings.RATE_LIMIT_WINDOW_MS,
        max_requests=settings.RATE_LIMIT_MAX_REQUESTS,
    )

    @app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next):
        key = f"{request.client.host}:{request.method}" if request.client else "unknown"
        decision = await rate_limiter.acheck(key)
        if not decision.allowed:
            return JSONResponse(
                status_code=429,
                content={"code": "rate_limited", "message": "Too many requests, please retry shortly"},
            )
        response = await call_next(request)
        return response

    # Log Pydantic validation errors so we can see exactly what failed
    from fastapi.exceptions import RequestValidationError

    def _format_validation_errors(errors: list[dict]) -> str:
        parts: list[str] = []
        for err in errors:
            loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
            msg = err.get("msg", "invalid value")
            parts.append(f"{loc}: {msg}" if loc else msg)
        return "; ".join(parts) if parts else "Validation error"

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        body = await request.body()
        errors = exc.errors()
        logger.warning(
            "422 Validation Error on %s %s — body=%s errors=%s",
            request.method, request.url.path, body.decode("utf-8", errors="replace")[:500], errors,
        )
        return JSONResponse(
            status_code=422,
            content={
                "detail": _format_validation_errors(errors),
                "errors": errors,
                "body": body.decode("utf-8", errors="replace")[:500],
            },
        )

    # Global AuthError handler
    @app.exception_handler(AuthError)
    async def auth_error_handler(request: Request, exc: AuthError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": str(exc)},
        )

    # Routes (all under /api prefix)
    app.include_router(auth.router, prefix="/api")
    app.include_router(invite.router, prefix="/api")
    app.include_router(market.router, prefix="/api")
    app.include_router(options.router, prefix="/api")
    app.include_router(positions.router, prefix="/api")
    app.include_router(funding.router, prefix="/api")
    app.include_router(collateral.router, prefix="/api")
    app.include_router(strategies.router, prefix="/api")
    app.include_router(rpc.router, prefix="/api")

    # WebSocket endpoint
    @app.websocket("/ws")
    async def ws_endpoint(websocket: WebSocket):
        comp = app.state.components
        await ws_module.websocket_endpoint(websocket, comp)

    # Health check
    @app.get("/health")
    async def health():
        comp = getattr(app.state, "components", None)

        # Determine active math kernel
        kernel = "python"
        kernel_version = None
        if os.environ.get("PERENNIA_USE_RUST_MATH") == "1":
            try:
                import perennia_math
                kernel_version_fn = getattr(perennia_math, "kernel_version", None)
                if kernel_version_fn is not None:
                    kernel = "rust"
                    kernel_version = kernel_version_fn()
            except ImportError:
                pass

        return {
            "status": "ok",
            "service": "perennia-python",
            "kernel": kernel,
            "kernel_version": kernel_version,
            "positions": await state.position_count(),
            "hedge_enabled": comp.hedge_engine is not None if comp is not None else False,
            "funding_next_in": round(comp.funding_engine.seconds_until_next_settlement) if comp is not None and comp.funding_engine else 0,
            "trading_halted": comp.risk_engine.is_halted if comp is not None and comp.risk_engine else False,
        }

    return app


app = create_app()
