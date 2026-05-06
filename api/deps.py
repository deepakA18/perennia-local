"""
Dependency injection — singleton component wiring.

Port of backend/src/lib/components.ts.
All engine instances created once at startup, shared across requests.
No more ProtocolState — uses async engine.state module.
"""

from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from core.vol_surface import VolSurface, vol_surface_for_symbol
from engine.funding_engine import FundingEngine
from engine.hedge_engine import HedgeConfig, HedgeEngine
from engine.options_book import OptionsBook
from engine.order_engine import OrderEngine
from engine.quote_engine import QuoteEngine
from engine.risk_engine import RiskConfig, RiskEngine
from exchange.client import PacificaClient
from exchange.account_stream import make_account_positions_handler
from exchange.constants import DATA_REST_URL, DATA_WS_URL, REST_URL, WS_URL
from exchange.signer import get_public_key, load_keypair
from exchange.websocket import PacificaWebSocket

logger = logging.getLogger(__name__)

_components: "Components | None" = None


def _safe_float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out > 0 else None


def _pick_price_from_payload(payload: Any) -> float | None:
    if isinstance(payload, (int, float, str)):
        return _safe_float(payload)
    if isinstance(payload, dict):
        for key in (
            "oracle_price",
            "mark_price",
            "mid_price",
            "price",
            "last_price",
            "oracle",
            "mark",
            "mid",
        ):
            price = _safe_float(payload.get(key))
            if price is not None:
                return price
        bids = payload.get("bids")
        asks = payload.get("asks")
        if isinstance(bids, list) and isinstance(asks, list) and bids and asks:
            bid0, ask0 = bids[0], asks[0]
            bid = _safe_float(bid0[0] if isinstance(bid0, (list, tuple)) and bid0 else bid0.get("price") if isinstance(bid0, dict) else None)
            ask = _safe_float(ask0[0] if isinstance(ask0, (list, tuple)) and ask0 else ask0.get("price") if isinstance(ask0, dict) else None)
            if bid is not None and ask is not None:
                return (bid + ask) / 2.0
    if isinstance(payload, list) and payload:
        return _pick_price_from_payload(payload[0])
    return None


def _pick_funding_from_payload(payload: Any) -> float | None:
    if isinstance(payload, dict):
        for key in ("funding_rate", "fundingRate"):
            rate = payload.get(key)
            if rate is None:
                continue
            try:
                return float(rate)
            except (TypeError, ValueError):
                continue
    return None


def _bootstrap_public_spots(api_url: str, symbols: list[str]) -> dict[str, float]:
    """Fetch best-effort public spot prices from Pacifica without auth."""
    out: dict[str, float] = {}
    url = api_url.rstrip("/") + "/info/prices"

    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        logger.warning("Public price bootstrap failed: %s", exc)
        return out

    # Pacifica can return wrapped payloads; handle both wrapped and direct forms.
    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload

    for symbol in symbols:
        candidate: Any = None
        if isinstance(data, dict):
            candidate = data.get(symbol) or data.get(symbol.upper()) or data.get(symbol.lower())
        elif isinstance(data, list):
            # Best-effort scan for entries tagged with symbol.
            for item in data:
                if isinstance(item, dict):
                    item_symbol = str(item.get("symbol") or item.get("asset") or "").upper()
                    if item_symbol == symbol.upper():
                        candidate = item
                        break

        price = _pick_price_from_payload(candidate)
        if price is not None:
            out[symbol.upper()] = price

    return out


def _fetch_public_markets(api_url: str, symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch market metadata (tick_size, lot_size, min/max order size, leverage, funding) from Pacifica /info."""
    out: dict[str, dict[str, Any]] = {}
    url = api_url.rstrip("/") + "/info"

    try:
        with httpx.Client(timeout=4.0) as client:
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        logger.warning("Public market info fetch failed: %s", exc)
        return out

    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    wanted = {s.upper() for s in symbols}

    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or item.get("asset") or "").upper()
            if symbol and symbol in wanted:
                out[symbol] = item
    elif isinstance(data, dict):
        for key, item in data.items():
            symbol = str(key).upper()
            if symbol in wanted and isinstance(item, dict):
                merged = dict(item)
                merged.setdefault("symbol", symbol)
                out[symbol] = merged

    return out


@dataclass
class Components:
    """All protocol components wired together."""

    vol_surface: VolSurface = field(default_factory=VolSurface)  # legacy — used by QuoteEngine
    _vol_surfaces: dict[str, VolSurface] = field(default_factory=dict)
    exchange_client: PacificaClient | None = None
    ws_feed: PacificaWebSocket | None = None
    account_ws: PacificaWebSocket | None = None  # private channels for hedge wallet
    hedge_engine: HedgeEngine | None = None
    funding_engine: FundingEngine | None = None
    risk_engine: RiskEngine | None = None
    options_book: OptionsBook | None = None
    order_engine: OrderEngine | None = None
    quote_engine: QuoteEngine | None = None
    active_symbols: list[str] = field(default_factory=lambda: ["BTC", "ETH", "SOL", "HYPE"])
    enable_background_tasks: bool = True
    data_api_url: str | None = None

    market_data_stale_seconds: float = 10.0
    # TTL for quoting/orders. Must exceed the slowest upstream feed cadence:
    # WS trades can gap on low-volume symbols (e.g. SOL options), REST poll
    # runs every 15s and the GBM sim every 5s, so 3s was tighter than any
    # fallback could satisfy and caused spurious 503s even in healthy runs.
    quote_ttl_seconds: float = 15.0
    funding_mark_stale_seconds: float = 60.0

    _spot_prices: dict[str, float] = field(default_factory=dict)
    _spot_updated_at: dict[str, float] = field(default_factory=dict)
    _recent_prices: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    _realized_vols: dict[str, float] = field(default_factory=dict)
    _market_info: dict[str, dict[str, Any]] = field(default_factory=dict)

    def get_market_info(self, symbol: str) -> dict[str, Any] | None:
        """Return mainnet market metadata (tick_size, lot_size, etc.) for a symbol, or None if unknown."""
        return self._market_info.get(symbol.upper())

    def get_all_market_info(self) -> dict[str, dict[str, Any]]:
        return dict(self._market_info)

    def _market_float(self, symbol: str, key: str) -> float | None:
        info = self._market_info.get(symbol.upper())
        if not info:
            return None
        try:
            value = float(info[key])
        except (KeyError, TypeError, ValueError):
            return None
        return value if value > 0 else None

    def get_lot_size(self, symbol: str) -> float | None:
        """Smallest increment of base asset per order (e.g. 0.00001 BTC)."""
        return self._market_float(symbol, "lot_size")

    def get_tick_size(self, symbol: str) -> float | None:
        """Smallest increment of price per order (e.g. $1 for BTC)."""
        return self._market_float(symbol, "tick_size")

    def get_min_order_notional_usd(self, symbol: str) -> float | None:
        """Minimum order size in USD notional (e.g. $10)."""
        return self._market_float(symbol, "min_order_size")

    def _get_vol_surface(self, symbol: str) -> VolSurface:
        """Get the per-asset vol surface, creating one on first access.

        Surface is built from the symbol's calibration in
        core.vol_surface._VOL_SURFACE_CONFIGS — unknown symbols fall back
        to BTC defaults.
        """
        if symbol not in self._vol_surfaces:
            self._vol_surfaces[symbol] = vol_surface_for_symbol(symbol)
        return self._vol_surfaces[symbol]

    def get_stale_external_vol_assets(self) -> list[str]:
        """Assets whose external IV (Deribit) has gone stale past the
        VolSurface threshold. Surfaces in get_risk_summary so operators
        can see external-feed health without scraping logs.
        """
        return [s for s, surf in self._vol_surfaces.items() if surf.is_external_stale()]

    def update_spot(self, symbol: str, price: float) -> None:
        self._spot_prices[symbol] = price
        self._spot_updated_at[symbol] = time.time()
        if symbol not in self._recent_prices:
            self._recent_prices[symbol] = []
        self._recent_prices[symbol].append((time.time(), price))
        # Keep last 1000 samples
        if len(self._recent_prices[symbol]) > 1000:
            self._recent_prices[symbol] = self._recent_prices[symbol][-500:]
        # Update per-asset vol surface (not the shared one)
        self._get_vol_surface(symbol).update_price(price, time.time())

    def get_spot_prices(self) -> dict[str, float]:
        return dict(self._spot_prices)

    def get_spot_price(self, symbol: str) -> float | None:
        return self._spot_prices.get(symbol)

    def get_fresh_spot(self, symbol: str, max_age_sec: float = 10.0) -> float | None:
        price = self._spot_prices.get(symbol)
        if price is None:
            return None
        updated_at = self._spot_updated_at.get(symbol, 0)
        if time.time() - updated_at > max_age_sec:
            return None
        return price

    def is_market_fresh(self, symbol: str) -> bool:
        updated_at = self._spot_updated_at.get(symbol, 0)
        return time.time() - updated_at < self.market_data_stale_seconds

    def get_market_snapshot(self, symbol: str, stale_after: float | None = None) -> Any:
        """Returns a simple snapshot object with .spot, .is_stale, .age, .vol attributes."""
        from dataclasses import dataclass as _dc

        @_dc
        class _Snap:
            spot: float | None
            is_stale: bool
            age: float | None
            vol: float | None

        threshold = stale_after or self.market_data_stale_seconds
        spot = self._spot_prices.get(symbol)
        updated_at = self._spot_updated_at.get(symbol, 0)
        age = time.time() - updated_at if updated_at else None
        is_stale = age is None or age > threshold
        return _Snap(spot=spot, is_stale=is_stale, age=age, vol=self.get_vol(symbol))

    def get_vol(self, symbol: str) -> float | None:
        vol = self._realized_vols.get(symbol)
        if vol and vol > 0:
            return vol
        surface = self._vol_surfaces.get(symbol)
        if surface and surface.is_ready:
            return surface.base_vol
        return 0.60  # default

    def set_vol(self, symbol: str, vol: float) -> None:
        self._realized_vols[symbol] = vol

    def get_recent_realized_vol(self, symbol: str) -> float | None:
        """Compute 5-minute realized vol from recent price samples."""
        samples = self._recent_prices.get(symbol, [])
        if len(samples) < 10:
            return None
        now = time.time()
        recent = [(ts, p) for ts, p in samples if now - ts < 300]
        if len(recent) < 5:
            return None
        returns = []
        for i in range(1, len(recent)):
            dt = recent[i][0] - recent[i - 1][0]
            if dt <= 0:
                continue
            log_ret = math.log(recent[i][1] / recent[i - 1][1])
            returns.append(log_ret)
        if not returns:
            return None
        var = sum(r * r for r in returns) / len(returns)
        annualized = math.sqrt(var * 8760)  # hourly to annual
        return annualized

    def get_market_statuses(self) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for symbol in self.active_symbols:
            spot = self._spot_prices.get(symbol)
            updated_at = self._spot_updated_at.get(symbol, 0)
            age = time.time() - updated_at if updated_at else None
            is_stale = age is None or age > self.market_data_stale_seconds
            result[symbol] = {
                "symbol": symbol,
                "spot": spot,
                "vol": self.get_vol(symbol),
                "last_update_ts": updated_at or None,
                "is_stale": is_stale,
                "age_seconds": round(age, 1) if age else None,
            }
        return result


def get_components() -> Components:
    global _components
    if _components is not None:
        return _components

    comp = Components()

    # Load keypair if available
    from api.lib.config import get_settings
    settings = get_settings()
    private_key = os.environ.get("PACIFICA_PRIVATE_KEY")
    api_url = os.environ.get("PACIFICA_API_URL", REST_URL)
    # BUILDER_CODE auto-resolves via api/lib/config.py based on PACIFICA_API_URL
    # (testnet: "Pacifica", mainnet: BUILDER_CODE_MAINNET). Override by setting
    # BUILDER_CODE in env directly (use "" to disable).
    builder_code = settings.BUILDER_CODE
    builder_fee_address = os.environ.get("BUILDER_FEE_ADDRESS")

    if private_key:
        try:
            keypair = load_keypair(private_key)
            pubkey = get_public_key(keypair)
            comp.exchange_client = PacificaClient(
                keypair=keypair,
                builder_code=builder_code,
                builder_address=builder_fee_address,
                base_url=api_url,
            )
            logger.info("Exchange client initialized: %s (%s)", api_url, pubkey[:8])
            if builder_fee_address:
                logger.info("Builder fee address: %s", builder_fee_address)

            # Private-channel WS for the protocol's hedge account.
            # Push-based perp-position state — replaces the post-fill
            # local update + REST poll pattern. The data feed (ws_feed
            # below) handles public market data on a separate connection.
            trading_ws_url = os.environ.get("PACIFICA_WS_URL", WS_URL)
            comp.account_ws = PacificaWebSocket(
                url=trading_ws_url,
                account=pubkey,
            )
            comp.account_ws.on(
                "account_positions",
                make_account_positions_handler(tracked_symbols=comp.active_symbols),
            )
            comp.account_ws.subscribe("account_positions")
            logger.info("Account WS feed: %s (account=%s...)", trading_ws_url, pubkey[:8])
        except Exception as e:
            logger.warning("Failed to initialize exchange client: %s", e)

    # Price data feed → mainnet (real prices for vol surface & quoting)
    data_ws_url = os.environ.get("PACIFICA_DATA_WS_URL", DATA_WS_URL)
    data_api_url = os.environ.get("PACIFICA_DATA_API_URL", DATA_REST_URL)
    comp.data_api_url = data_api_url
    if data_ws_url:
        # Public-data feed: this WS is constructed WITHOUT an `account`
        # because we only subscribe to public channels here. To add
        # real-time hedge-state streams (account_positions, account_trades)
        # later, build a SECOND PacificaWebSocket pointed at the trading
        # WS endpoint with `account=<protocol_hedge_wallet_pubkey>` —
        # those private subscriptions would replace the post-fill +
        # REST-sync pattern in hedge_engine with push-based state.
        comp.ws_feed = PacificaWebSocket(url=data_ws_url)
        # "prices" streams every symbol on a ~3s cadence. Per-symbol "trades"
        # fills in between ticks when the market is active. We don't consume
        # the "book" (orderbook) stream, so don't subscribe to it.
        for symbol in comp.active_symbols:
            comp.ws_feed.subscribe(f"trades.{symbol}")
        comp.ws_feed.subscribe("prices")
        logger.info("Data WS feed: %s (mainnet prices)", data_ws_url)
    logger.info("Data REST feed: %s (mainnet prices)", data_api_url)

    # Engine components — no more ProtocolState dependency
    comp.funding_engine = FundingEngine(
        mark_stale_after_seconds=comp.funding_mark_stale_seconds,
    )
    comp.quote_engine = QuoteEngine(
        vol_surface=comp.vol_surface,
        get_vol_surface=comp._get_vol_surface,
    )
    comp.risk_engine = RiskEngine(
        config=RiskConfig(),
        get_vol_for_asset=comp.get_vol,
    )
    comp.options_book = OptionsBook(
        hedge_engine=None,  # decoupled
        risk_engine=comp.risk_engine,
        quote_engine=comp.quote_engine,
    )

    if comp.exchange_client:
        comp.hedge_engine = HedgeEngine(
            client=comp.exchange_client,
            config=HedgeConfig(),
            get_spot_price=comp.get_spot_price,
            get_lot_size=comp.get_lot_size,
            get_min_order_notional_usd=comp.get_min_order_notional_usd,
            risk_engine=comp.risk_engine,
        )

    comp.order_engine = OrderEngine(
        options_book=comp.options_book,
        quote_engine=comp.quote_engine,
        risk_engine=comp.risk_engine,
        hedge_engine=comp.hedge_engine,
        get_fresh_spot=comp.get_fresh_spot,
        get_spot_prices=comp.get_spot_prices,
        get_vol=comp.get_vol,
        quote_ttl_sec=comp.quote_ttl_seconds,
    )

    # Bootstrap public spots from mainnet data feed; fallback to conservative defaults only when unavailable.
    boot = _bootstrap_public_spots(data_api_url, comp.active_symbols)
    for symbol in comp.active_symbols:
        seeded = boot.get(symbol)
        if seeded is not None:
            comp.update_spot(symbol, seeded)

    # Fetch market metadata (tick/lot size, leverage, funding) from mainnet so
    # strike/order params match the real exchange even while trades route to testnet.
    comp._market_info = _fetch_public_markets(data_api_url, comp.active_symbols)
    if comp._market_info:
        logger.info("Market info loaded from mainnet: %s", sorted(comp._market_info.keys()))

    if comp.get_spot_price("BTC") is None:
        comp.update_spot("BTC", 70000.0)
    if comp.get_spot_price("ETH") is None:
        comp.update_spot("ETH", 3500.0)
    if comp.get_spot_price("SOL") is None:
        comp.update_spot("SOL", 180.0)
    if comp.get_spot_price("HYPE") is None:
        comp.update_spot("HYPE", 20.0)

    comp.set_vol("BTC", 0.62)

    _components = comp
    return comp
