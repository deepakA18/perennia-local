import React, { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import { toast } from 'sonner';
import { AreaChart, Area, XAxis, YAxis, Tooltip, ResponsiveContainer } from 'recharts';
import { useMountEffect } from './hooks/useMountEffect';
import TradeHeader from './components/TradeHeader';
import ChartPanel from './components/ChartPanel';
import OptionChainPanel, { type ChainPeriod, type ChainStrikeCount, type SpreadType } from './components/OptionChainPanel';
import OrderPanel, { type OrderLeg, type SubmitOrderRequest } from './components/OrderPanel';
import StrategyBuilder from './components/StrategyBuilder';
import FundingPanel from './components/FundingPanel';
import { DepositDialog, WithdrawDialog } from './components/DepositWithdrawDialog';
import ConfirmDialog, { shouldSkipConfirm } from './components/ConfirmDialog';
import { useWebSocket } from './hooks/useWebSocket';
import { useOptions } from './hooks/useOptions';
import { usePositions } from './hooks/usePositions';
import { useFundingCountdown } from './hooks/useFunding';
import { useAuth } from './hooks/useAuth';
import { useWalletSetup } from './hooks/useWalletSetup';
import { useCollateral } from './hooks/useCollateral';
import { useWalletBalance } from './hooks/useWalletBalance';
import { useSolBalance } from './hooks/useSolBalance';
import { fetchJSON, setAuthTokenGetter } from './lib/api';
import { fmtPrice, fmtGreek } from './lib/format';
import type { OptionQuote, OptionsOrder, Position, PortfolioGreeks, HedgeStatus, StrategyAnalysis, StrategyLeg, Trade } from './lib/types';
import { useTheme } from './ThemeContext';

const EMPTY_GREEKS: PortfolioGreeks = { net_delta: 0, net_gamma: 0, net_theta: 0, net_vega: 0, position_count: 0 };
const EMPTY_HEDGE: HedgeStatus = { symbol: 'BTC', target_delta: 0, current_hedge: 0, deficit: 0, is_balanced: true };
const BREAKPOINT_MOBILE = 640;
const BREAKPOINT_TABLET = 1024;

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);

type SplitterDir = 'h' | 'v';

interface SplitterProps {
  dir: SplitterDir;
  onDelta: (delta: number) => void;
  onReset?: () => void;
}

const Splitter = React.memo(function Splitter({ dir, onDelta, onReset }: SplitterProps) {
  const { t: { ACCENT }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const [hot, setHot] = useState(false);
  const [dragging, setDragging] = useState(false);

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const axis = dir === 'h' ? 'clientX' : 'clientY';
    let last = e[axis];

    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = dir === 'h' ? 'ew-resize' : 'ns-resize';
    document.body.style.userSelect = 'none';
    setDragging(true);

    const onMove = (ev: PointerEvent) => {
      const current = ev[axis];
      const delta = current - last;
      last = current;
      onDelta(delta);
    };

    const onUp = () => {
      setDragging(false);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
    };

    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  };

  return (
    <div
      onPointerDown={onPointerDown}
      onDoubleClick={() => onReset?.()}
      onMouseEnter={() => setHot(true)}
      onMouseLeave={() => setHot(false)}
      style={{
        [dir === 'h' ? 'width' : 'height']: 6,
        cursor: dir === 'h' ? 'ew-resize' : 'ns-resize',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        flexShrink: 0, zIndex: 12,
        background: hot || dragging ? 'rgba(0,229,255,0.12)' : 'transparent',
        transition: 'background 0.12s', touchAction: 'none',
      }}
      title={onReset ? 'Drag to resize · double-click to reset' : 'Drag to resize'}
    >
      <div style={{
        width: dir === 'h' ? 1 : '100%',
        height: dir === 'h' ? '100%' : 1,
        background: hot || dragging ? ACCENT : LINE,
        transition: 'background 0.12s',
      }} />
    </div>
  );
});

const API = '/api';

async function fetchTradeHistory(user: string): Promise<Trade[]> {
  try {
    const params = new URLSearchParams({ user });
    const res = await fetchJSON<{ trades?: Trade[] }>(`${API}/trades?${params.toString()}`);
    return res.trades ?? [];
  } catch {
    return [];
  }
}

type ActivityTab = 'positions' | 'assets' | 'open_orders' | 'funding_rate';

function fmtTs(ts: number | null): string {
  if (!ts) return '—';
  const ms = ts > 1_000_000_000_000 ? ts : ts * 1000;
  return new Date(ms).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/* ── Trade page activity panel ── */
function PositionsPanel({
  positions,
  greeks,
  orders,
  onClose,
  onCloseAll,
  onCancelOrder,
  asset,
}: {
  positions: Position[];
  greeks: PortfolioGreeks;
  orders: OptionsOrder[];
  onClose: (id: string) => void;
  onCloseAll: () => void;
  onCancelOrder: (id: string) => void;
  asset: string;
}) {
  const { t: { BG, PANEL, SURFACE, BORDER, WHITE, GRAY, DIM, GREEN, RED, ACCENT, HIGHLIGHT, CYAN, MONO } } = useTheme();
  const [activeTab, setActiveTab] = useState<ActivityTab>('positions');
  const totalPnl = positions.reduce((s, p) => s + p.unrealized_pnl, 0);

  // Close position confirmation
  const CONFIRM_CLOSE_KEY = 'perennia:skip_close_confirm';
  const CONFIRM_CLOSE_ALL_KEY = 'perennia:skip_close_all_confirm';
  const [closeConfirmPos, setCloseConfirmPos] = useState<Position | null>(null);
  const [closeAllConfirmOpen, setCloseAllConfirmOpen] = useState(false);

  const handleCloseClick = useCallback((pos: Position) => {
    if (shouldSkipConfirm(CONFIRM_CLOSE_KEY)) {
      onClose(pos.id);
    } else {
      setCloseConfirmPos(pos);
    }
  }, [onClose]);

  const handleCloseAllClick = useCallback(() => {
    if (shouldSkipConfirm(CONFIRM_CLOSE_ALL_KEY)) {
      onCloseAll();
    } else {
      setCloseAllConfirmOpen(true);
    }
  }, [onCloseAll]);

  const assets = useMemo(() => {
    const map = new Map<string, { asset: string; count: number; size: number; pnl: number; delta: number }>();
    for (const p of positions) {
      const curr = map.get(p.asset) ?? { asset: p.asset, count: 0, size: 0, pnl: 0, delta: 0 };
      curr.count += 1;
      curr.size += p.size;
      curr.pnl += p.unrealized_pnl;
      curr.delta += p.delta;
      map.set(p.asset, curr);
    }
    return Array.from(map.values()).sort((a, b) => a.asset.localeCompare(b.asset));
  }, [positions]);

  // Render positions in a stable order so they don't shuffle on every REST/WS
  // refresh. Sorting by opened_at ascending keeps existing rows fixed and
  // appends new positions at the bottom. id is the tiebreaker for the
  // (rare) case where two positions share an opened_at timestamp.
  const sortedPositions = useMemo(
    () => [...positions].sort((a, b) =>
      a.opened_at !== b.opened_at
        ? a.opened_at - b.opened_at
        : a.id.localeCompare(b.id),
    ),
    [positions],
  );

  const tabs: Array<{ key: ActivityTab; label: string }> = [
    { key: 'positions', label: `Positions${positions.length ? ` (${positions.length})` : ''}` },
    { key: 'assets', label: `Assets${assets.length ? ` (${assets.length})` : ''}` },
    { key: 'open_orders', label: `Open Orders${orders.length ? ` (${orders.length})` : ''}` },
    { key: 'funding_rate', label: 'Funding Rate' },
  ];

  const thStyle = (align: 'left' | 'right' = 'right'): React.CSSProperties => ({
    padding: '4px 10px', textAlign: align,
    fontSize: 9, color: GRAY, letterSpacing: '0.06em',
    borderBottom: `1px solid ${BORDER}`, whiteSpace: 'nowrap', fontWeight: 700,
    background: SURFACE, position: 'sticky', top: 0, zIndex: 1,
  });

  const tdStyle = (align: 'left' | 'right' = 'right', color: string = WHITE, weight = 400): React.CSSProperties => ({
    padding: '0 10px', textAlign: align, color, fontWeight: weight, whiteSpace: 'nowrap',
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', background: BG, overflow: 'hidden' }}>
      <div style={{
        display: 'flex', alignItems: 'center', background: PANEL,
        borderBottom: `1px solid ${BORDER}`, flexShrink: 0, padding: '0 14px', height: 34,
        fontFamily: MONO,
      }}>
        <div style={{ display: 'flex', gap: 4, overflowX: 'auto', scrollbarWidth: 'thin' }}>
          {tabs.map(tab => {
            const active = activeTab === tab.key;
            return (
              <button
                key={tab.key}
                onClick={() => setActiveTab(tab.key)}
                style={{
                  border: 'none',
                  background: active ? SURFACE : 'transparent',
                  color: active ? WHITE : GRAY,
                  borderBottom: active ? `2px solid ${CYAN}` : '2px solid transparent',
                  fontFamily: MONO,
                  fontSize: 11,
                  padding: '6px 10px',
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                }}
              >
                {tab.label}
              </button>
            );
          })}
        </div>
        <div style={{ flex: 1 }} />
        {activeTab === 'positions' && positions.length > 0 && (
          <div style={{ display: 'flex', gap: 14, fontSize: 11, alignItems: 'center' }}>
            <span style={{ color: GRAY }}>P&L</span>
            <span style={{ fontWeight: 700, color: totalPnl >= 0 ? GREEN : RED }}>
              {totalPnl >= 0 ? '+' : ''}{fmtPrice(totalPnl)}
            </span>
            <span style={{ color: DIM }}>|</span>
            <span style={{ color: GRAY }}>Δ</span>
            <span style={{ fontWeight: 700, color: greeks.net_delta >= 0 ? GREEN : RED }}>
              {fmtGreek(greeks.net_delta)}
            </span>
            {positions.length > 1 && (
              <button
                onClick={handleCloseAllClick}
                title="Close every open position"
                style={{
                  fontFamily: MONO, fontSize: 10, fontWeight: 700, letterSpacing: '0.06em',
                  padding: '3px 10px', cursor: 'pointer', marginLeft: 4,
                  background: 'transparent', color: RED,
                  border: `1px solid rgba(255,23,68,0.35)`, borderRadius: 3,
                  transition: 'all 0.12s',
                }}
                onMouseEnter={e => {
                  const el = e.currentTarget as HTMLElement;
                  el.style.background = 'rgba(255,23,68,0.08)';
                  el.style.borderColor = 'rgba(255,23,68,0.55)';
                }}
                onMouseLeave={e => {
                  const el = e.currentTarget as HTMLElement;
                  el.style.background = 'transparent';
                  el.style.borderColor = 'rgba(255,23,68,0.35)';
                }}
              >
                CLOSE ALL
              </button>
            )}
          </div>
        )}
      </div>

      <div style={{ flex: 1, overflowY: 'auto', background: BG }}>
        {activeTab === 'positions' && (
          positions.length === 0 ? (
            <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: MONO, fontSize: 11, color: DIM, letterSpacing: '0.08em' }}>
              NO OPEN POSITIONS
            </div>
          ) : (
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
              <thead>
                <tr>
                  {['SYMBOL', 'SIDE', 'SIZE', 'ENTRY', 'MARK', 'P&L', 'FUNDING', 'Δ', ''].map(h => (
                    <th key={h} style={thStyle(h === 'SYMBOL' ? 'left' : 'right')}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {sortedPositions.map((pos, i) => {
                  const pnlColor = pos.unrealized_pnl >= 0 ? GREEN : RED;
                  return (
                    <tr key={pos.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${BORDER}`, height: 28 }}>
                      <td style={tdStyle('left', ACCENT, 700)}>{pos.asset} {pos.option_type === 'call' ? 'C' : 'P'}{pos.strike.toLocaleString()}</td>
                      <td style={tdStyle()}>
                        <span style={{
                          fontSize: 10, fontWeight: 700, padding: '1px 6px',
                          color: pos.is_long ? GREEN : RED,
                          background: pos.is_long ? 'rgba(24,199,134,0.1)' : 'rgba(255,99,120,0.1)',
                        }}>{pos.is_long ? 'LONG' : 'SHORT'}</span>
                      </td>
                      <td style={tdStyle()}>{pos.size.toFixed(2)}</td>
                      <td style={tdStyle(undefined, GRAY)}>{fmtPrice(pos.entry_mark)}</td>
                      <td style={tdStyle(undefined, WHITE, 600)}>{fmtPrice(pos.current_mark)}</td>
                      <td style={tdStyle(undefined, pnlColor, 700)}>{pos.unrealized_pnl >= 0 ? '+' : ''}{fmtPrice(pos.unrealized_pnl)}</td>
                      <td style={tdStyle(undefined, HIGHLIGHT)}>{fmtPrice(pos.accumulated_funding)}</td>
                      <td style={tdStyle(undefined, CYAN)}>{fmtGreek(pos.delta)}</td>
                      <td style={tdStyle()}>
                        <button onClick={() => handleCloseClick(pos)} style={{
                          fontFamily: MONO, fontSize: 9, padding: '2px 8px', cursor: 'pointer',
                          background: 'transparent', border: `1px solid rgba(255,23,68,0.35)`, color: RED,
                        }}>
                          CLOSE
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )
        )}

        {activeTab === 'assets' && (
          assets.length === 0 ? (
            <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: MONO, fontSize: 11, color: DIM, letterSpacing: '0.08em' }}>
              NO ASSET EXPOSURE
            </div>
          ) : (
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
              <thead>
                <tr>
                  <th style={thStyle('left')}>ASSET</th>
                  <th style={thStyle()}>POSITIONS</th>
                  <th style={thStyle()}>TOTAL SIZE</th>
                  <th style={thStyle()}>NET Δ</th>
                  <th style={thStyle()}>UNREALIZED P&L</th>
                </tr>
              </thead>
              <tbody>
                {assets.map((a, i) => (
                  <tr key={a.asset} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${BORDER}`, height: 28 }}>
                    <td style={tdStyle('left', ACCENT, 700)}>{a.asset}</td>
                    <td style={tdStyle()}>{a.count}</td>
                    <td style={tdStyle()}>{a.size.toFixed(2)}</td>
                    <td style={tdStyle(undefined, a.delta >= 0 ? GREEN : RED, 700)}>{fmtGreek(a.delta)}</td>
                    <td style={tdStyle(undefined, a.pnl >= 0 ? GREEN : RED, 700)}>{a.pnl >= 0 ? '+' : ''}{fmtPrice(a.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}

        {activeTab === 'open_orders' && (
          orders.length === 0 ? (
            <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: MONO, fontSize: 11, color: DIM, letterSpacing: '0.08em' }}>
              NO OPEN ORDERS
            </div>
          ) : (
            <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
              <thead>
                <tr>
                  {['SYMBOL', 'SIDE', 'SIZE', 'TYPE', 'LIMIT', 'STATUS', 'TIME', ''].map(h => (
                    <th key={h} style={thStyle(h === 'SYMBOL' ? 'left' : 'right')}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {orders.map((o, i) => (
                  <tr key={o.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${BORDER}`, height: 28 }}>
                    <td style={tdStyle('left', ACCENT, 700)}>{o.asset} {o.option_type === 'call' ? 'C' : 'P'}{o.strike.toLocaleString()}</td>
                    <td style={tdStyle(undefined, o.is_long ? GREEN : RED, 700)}>{o.is_long ? 'BUY' : 'SELL'}</td>
                    <td style={tdStyle()}>{o.size.toFixed(2)}</td>
                    <td style={tdStyle(undefined, GRAY)}>{o.order_type.toUpperCase()}</td>
                    <td style={tdStyle()}>{o.limit_price != null ? fmtPrice(o.limit_price) : '—'}</td>
                    <td style={tdStyle(undefined, HIGHLIGHT, 700)}>{o.status.toUpperCase()}</td>
                    <td style={tdStyle(undefined, GRAY)}>{fmtTs(o.created_at)}</td>
                    <td style={tdStyle()}>
                      <button
                        onClick={() => onCancelOrder(o.id)}
                        style={{
                          fontFamily: MONO, fontSize: 9, padding: '2px 8px', cursor: 'pointer',
                          background: 'transparent', border: `1px solid rgba(255,23,68,0.35)`, color: RED,
                        }}
                      >
                        CANCEL
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        )}

        {activeTab === 'funding_rate' && (
          <FundingPanel asset={asset} />
        )}
      </div>

      {/* Close position confirmation dialog */}
      <ConfirmDialog
        open={closeConfirmPos !== null}
        title="Close Position"
        storageKey={CONFIRM_CLOSE_KEY}
        rows={closeConfirmPos ? [
          { label: 'Side', value: closeConfirmPos.is_long ? 'Long' : 'Short', color: closeConfirmPos.is_long ? GREEN : RED },
          { label: 'Symbol', value: `${closeConfirmPos.asset} $${closeConfirmPos.strike.toLocaleString()} ${closeConfirmPos.option_type === 'call' ? 'Call' : 'Put'}` },
          { label: 'Size', value: closeConfirmPos.size.toFixed(2) },
          { label: 'P&L', value: `${closeConfirmPos.unrealized_pnl >= 0 ? '+' : ''}${fmtPrice(closeConfirmPos.unrealized_pnl)}`, color: closeConfirmPos.unrealized_pnl >= 0 ? GREEN : RED },
        ] : []}
        confirmLabel="Close Position"
        onConfirm={() => { if (closeConfirmPos) onClose(closeConfirmPos.id); setCloseConfirmPos(null); }}
        onCancel={() => setCloseConfirmPos(null)}
      />

      {/* Close-all confirmation dialog */}
      <ConfirmDialog
        open={closeAllConfirmOpen}
        title="Close All Positions"
        storageKey={CONFIRM_CLOSE_ALL_KEY}
        rows={[
          { label: 'Positions', value: String(positions.length) },
          {
            label: 'Total P&L',
            value: `${totalPnl >= 0 ? '+' : ''}${fmtPrice(totalPnl)}`,
            color: totalPnl >= 0 ? GREEN : RED,
          },
          { label: 'Net Δ', value: fmtGreek(greeks.net_delta) },
        ]}
        confirmLabel={`Close ${positions.length} Position${positions.length === 1 ? '' : 's'}`}
        onConfirm={() => { onCloseAll(); setCloseAllConfirmOpen(false); }}
        onCancel={() => setCloseAllConfirmOpen(false)}
      />
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════════
   App — Hybrid TradeStation + Crypto layout
   Header → Chain (left) | Chart + OrderPanel (right) → Positions
═══════════════════════════════════════════════════════════════ */
export default function App() {
  const { t: { BG, SURFACE, WHITE, DIM, RED, GREEN, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const [tab, setTab] = useState('trade');
  const [asset, setAsset] = useState('BTC');
  const [quotes, setQuotes] = useState<OptionQuote[]>([]);
  const [positions, setPositions] = useState<Position[]>([]);
  const [orders, setOrders] = useState<OptionsOrder[]>([]);
  const [orderHistory, setOrderHistory] = useState<OptionsOrder[]>([]);
  const [tradeHistory, setTradeHistory] = useState<Trade[]>([]);
  const [tradeHistoryLoading, setTradeHistoryLoading] = useState(false);
  const [greeks, setGreeks] = useState<PortfolioGreeks>(EMPTY_GREEKS);
  const [hedge, setHedge] = useState<HedgeStatus>(EMPTY_HEDGE);
  const [spot, setSpot] = useState(0);
  const [strikes, setStrikes] = useState<number[]>([]);
  const [spread, setSpread] = useState<SpreadType>('Vertical');
  const [chainStrikeCount, setChainStrikeCount] = useState<ChainStrikeCount>(20);
  const [chainPeriod, setChainPeriod] = useState<ChainPeriod>('EV');
  const [fundingRaw, setFundingRaw] = useState(3600);
  const [orderLegs, setOrderLegs] = useState<OrderLeg[]>([]);
  const [orderNotice, setOrderNotice] = useState<string | null>(null);
  const [chainLoading, setChainLoading] = useState(false);
  const legCounterRef = useRef(0);
  const [depositOpen, setDepositOpen] = useState(false);
  const [withdrawOpen, setWithdrawOpen] = useState(false);
  const [executedStrategyAnalysis, setExecutedStrategyAnalysis] = useState<StrategyAnalysis | null>(null);
  const [executedStrategyBaseSize, setExecutedStrategyBaseSize] = useState<number | null>(null);
  const [portfolioView, setPortfolioView] = useState<'positions' | 'orders' | 'trades'>('positions');
  const [portfolioSeriesMetric, setPortfolioSeriesMetric] = useState<'equity' | 'pnl'>('equity');
  const [portfolioSeries, setPortfolioSeries] = useState<Array<{ t: number; equity: number; pnl: number }>>([]);
  /* priceHistory removed — chart is a separate ChartPanel above OrderPanel in the right column */

  /* Layout state */
  const [rightW, setRightW] = useState(340);
  const [positionsH, setPositionsH] = useState(140);
  const [chartH, setChartH] = useState(260);
  const { masterWallet, login, logout, authenticated, ready, getAuthToken } = useAuth();
  const handleWalletAction = useCallback(() => {
    if (!ready) return;
    if (authenticated) {
      void logout().then(() => { window.location.reload(); }).catch((logoutError) => {
        console.error('Failed to log out:', logoutError);
        window.location.reload();
      });
    } else {
      login();
    }
  }, [authenticated, login, logout, ready]);

  // Register on first login — backend creates/retrieves a Privy server agentWallet.
  // Fires automatically the moment masterWallet becomes available.
  const { agentWallet, registering: agentWalletRegistering } = useWalletSetup({ authenticated, masterWallet });

  // Monitor SOL balance on the agent wallet — needed for on-chain gas fees.
  const { balance: agentSolBalance, refresh: refreshSolBalance } = useSolBalance(agentWallet ?? null);

  // Account balance state — populated after wsUser is defined below
  const { getBalance } = useCollateral();
  const { mint: usdpMint } = useWalletBalance(masterWallet ?? null);
  const [accountBalance, setAccountBalance] = useState<{ cashBalance: number; equity: number; marginLocked: number; withdrawable: number; marginState?: string } | null>(null);

  const [viewportW, setViewportW] = useState(
    typeof window !== 'undefined' ? window.innerWidth : 1280,
  );
  const [viewportH, setViewportH] = useState(
    typeof window !== 'undefined' ? window.innerHeight : 900,
  );

  // Stable anonymous ID per browser session — avoids sharing state across users
  const anonId = useMemo(() => {
    const key = 'g-opts-anon-id';
    const stored = sessionStorage.getItem(key);
    if (stored) return stored;
    const id = 'anon-' + Math.random().toString(36).slice(2, 10);
    sessionStorage.setItem(key, id);
    return id;
  }, []);
  // agentWallet (server-created Privy wallet) is the canonical user ID.
  // Never fall back to a Privy DID — it's not a valid Solana address.
  const wsUser = agentWallet || anonId;
  const walletConnected = !!(masterWallet || agentWallet);

  // One-shot fetch on mount; subsequent updates come from the WS broadcast.
  const refreshBalance = useCallback(async () => {
    const b = await getBalance(wsUser);
    if (b) setAccountBalance({ cashBalance: b.cashBalance, equity: b.equity, marginLocked: b.marginLocked, withdrawable: b.withdrawable, marginState: b.marginState });
  }, [wsUser, getBalance]);

  // One-shot fetch on mount / user change. Subsequent updates come from
  // the WS broadcast (balance is included in every per-user payload at
  // 1s cadence) — polling is unnecessary and would only race the WS.
  useEffect(() => { void refreshBalance(); }, [refreshBalance]);

  const { data: ws, connected: wsConnected } = useWebSocket(wsUser);
  const {
    getChain,
    closePosition,
    closeAllPositions,
    submitOrder,
    precheckBatch,
    submitStrategy,
    getOrders,
    cancelOrder,
    analyzeStrategy,
    error,
  } = useOptions();
  const { getPositions } = usePositions();
  const countdown = useFundingCountdown(fundingRaw);
  const activeOrderStatusFilter = 'created,open,partially_filled';
  const historyOrderStatusFilter = 'filled,cancelled,expired,rejected';

  const refreshPositions = useCallback(async () => {
    if (!wsUser) return;
    const result = await getPositions(wsUser);
    if (result?.positions) setPositions(result.positions);
  }, [wsUser, getPositions]);

  useEffect(() => {
    setAuthTokenGetter(getAuthToken);
    return () => setAuthTokenGetter(null);
  }, [getAuthToken]);

  useEffect(() => {
    if (!error) return;
    setOrderNotice(error);
    toast.error(error);
  }, [error]);

  const isMobile = viewportW < BREAKPOINT_MOBILE;
  const isTablet = viewportW >= BREAKPOINT_MOBILE && viewportW < BREAKPOINT_TABLET;
  const hasPositions = positions.length > 0;

  /* Derived layout bounds — right panel (OrderPanel + chart) */
  const showRightPanel = !isMobile && !isTablet;
  const rightMin = 280;
  const rightMax = Math.min(420, Math.floor(viewportW * 0.32));
  const effectiveRightW = showRightPanel ? clamp(rightW, rightMin, rightMax) : 0;
  const positionsMin = hasPositions ? 80 : 40;
  const positionsMax = Math.max(positionsMin + 20, Math.min(280, Math.floor(viewportH * 0.30)));
  const effectivePositionsH = clamp(
    hasPositions ? positionsH : Math.min(positionsH, 60),
    positionsMin,
    positionsMax,
  );

  /* Window resize — Rule 4: mount-once browser API subscription */
  useMountEffect(() => {
    if (typeof window === 'undefined') return;
    const onResize = () => {
      setViewportW(window.innerWidth);
      setViewportH(window.innerHeight);
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  });

  /* WS updates — consume per-user data from WS so the UI ticks at 1s
   * without REST polling. Chain quotes still come from REST (respects
   * user's strike count / period filters that the WS doesn't know). */
  useEffect(() => {
    if (!ws) return;
    if (ws.positions) setPositions(ws.positions);
    if (ws.orders) setOrders(ws.orders);
    if (ws.portfolio_greeks) setGreeks(ws.portfolio_greeks);
    if (ws.balance) {
      setAccountBalance({
        cashBalance: ws.balance.cashBalance,
        equity: ws.balance.equity,
        marginLocked: ws.balance.marginLocked,
        withdrawable: ws.balance.withdrawable,
        marginState: ws.balance.marginState,
      });
    }

    // WS compatibility: backend may send either a single hedge object
    // or an asset-keyed hedge map, e.g. { BTC: {...}, ETH: {...} }.
    const rawHedge = ws.hedge;
    let nextHedge = EMPTY_HEDGE;
    if (rawHedge && typeof rawHedge === 'object') {
      if ('deficit' in rawHedge && 'is_balanced' in rawHedge) {
        nextHedge = rawHedge as HedgeStatus;
      } else {
        const hedgeMap = rawHedge as Record<string, HedgeStatus>;
        nextHedge = hedgeMap[asset] ?? hedgeMap.BTC ?? Object.values(hedgeMap)[0] ?? EMPTY_HEDGE;
      }
    }
    setHedge(nextHedge);

    if (ws.spot?.[asset]) {
      setSpot(ws.spot[asset]);
    }
    if (ws.funding_countdown !== undefined) setFundingRaw(ws.funding_countdown);
  }, [ws, asset]);

  useEffect(() => {
    let cancelled = false;
    const run = async () => {
      const [openOrders, historyOrders] = await Promise.all([
        getOrders(wsUser, activeOrderStatusFilter),
        getOrders(wsUser, historyOrderStatusFilter),
      ]);
      if (cancelled) return;
      if (openOrders) {
        setOrders(openOrders.orders);
      }
      if (historyOrders) {
        setOrderHistory(historyOrders.orders);
      }
    };
    void run();
    return () => { cancelled = true; };
  }, [activeOrderStatusFilter, getOrders, historyOrderStatusFilter, wsUser]);

  useEffect(() => {
    const t = window.setInterval(async () => {
      const historyOrders = await getOrders(wsUser, historyOrderStatusFilter);
      if (historyOrders) setOrderHistory(historyOrders.orders);
    }, 15_000);
    return () => window.clearInterval(t);
  }, [getOrders, historyOrderStatusFilter, wsUser]);

  const refreshTradeHistory = useCallback(async () => {
    if (!walletConnected) {
      setTradeHistory([]);
      return;
    }
    setTradeHistoryLoading(true);
    const trades = await fetchTradeHistory(wsUser);
    setTradeHistory(trades);
    setTradeHistoryLoading(false);
  }, [walletConnected, wsUser]);

  useEffect(() => {
    void refreshTradeHistory();
  }, [refreshTradeHistory]);

  useEffect(() => {
    const t = window.setInterval(() => { void refreshTradeHistory(); }, 15_000);
    return () => window.clearInterval(t);
  }, [refreshTradeHistory]);

  const refreshChain = useCallback(async (showLoading = false) => {
    if (showLoading) setChainLoading(true);
    const d = await getChain(asset, { period: chainPeriod, strikeCount: chainStrikeCount });
    if (d) {
      if (d.quotes?.length > 0) setQuotes(d.quotes);
      if (d.spot != null) setSpot(d.spot);
      if (d.strikes?.length > 0) setStrikes(d.strikes);
    }
    if (showLoading) setChainLoading(false);
  }, [asset, chainPeriod, chainStrikeCount, getChain]);

  const handleAssetChange = useCallback((next: string) => {
    setAsset(next);
    setOrderLegs([]);
    setExecutedStrategyAnalysis(null);
    setExecutedStrategyBaseSize(null);
    setChainLoading(true);
  }, []);

  /* Initial + filter-driven load — show loading overlay */
  useEffect(() => {
    void refreshChain(true);
  }, [refreshChain]);

  /* Keep chain fresh — REST is the source of truth for quotes (respects user
   * filters). 1s cadence gives the trader a chain that ticks with spot;
   * each chain query is in-memory + 2 cheap DB lookups so the cost is
   * negligible at testnet scale. */
  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshChain();
    }, 1_000);
    return () => window.clearInterval(timer);
  }, [refreshChain]);

  /* Handlers */
  const handleAddLeg = useCallback((leg: Omit<OrderLeg, 'id'>) => {
    legCounterRef.current += 1;
    setExecutedStrategyAnalysis(null);
    setExecutedStrategyBaseSize(null);
    setOrderLegs(prev => [...prev, { ...leg, id: `leg-${Date.now()}-${legCounterRef.current}` }]);
  }, []);

  const handleRemoveLeg = useCallback((id: string) => {
    setExecutedStrategyAnalysis(null);
    setExecutedStrategyBaseSize(null);
    setOrderLegs(prev => prev.filter(l => l.id !== id));
  }, []);

  const handleSubmitOrder = useCallback(async (request: SubmitOrderRequest) => {
    if (authenticated && !agentWallet) {
      const msg = 'Wallet setup in progress. Please wait for your trading wallet to finish registering.';
      setOrderNotice(msg);
      toast.error(msg);
      return;
    }

    // Defensive: also guard here in case button state and balance arrive out of sync
    if (agentSolBalance !== null && agentSolBalance < 0.001) {
      const msg = 'Agent wallet has no SOL for gas — deposit SOL first.';
      setOrderNotice(msg);
      toast.warning(msg, {
        action: { label: 'Deposit SOL', onClick: () => setDepositOpen(true) },
        duration: 8000,
      });
      return;
    }

    if (!request.legs.length) {
      const msg = 'Select at least one leg before placing an order.';
      setOrderNotice(msg);
      toast.error(msg);
      return;
    }

    if (!(request.qty > 0)) {
      const msg = 'Order size must be greater than 0.';
      setOrderNotice(msg);
      toast.error(msg);
      return;
    }

    if ((request.orderType === 'limit' || request.orderType === 'stop_limit') && !(request.limitPrice != null)) {
      const msg = 'Limit price is required for limit and stop-limit orders.';
      setOrderNotice(msg);
      toast.error(msg);
      return;
    }

    if ((request.orderType === 'stop' || request.orderType === 'stop_limit') && !(request.stopPrice != null)) {
      const msg = 'Stop price is required for stop and stop-limit orders.';
      setOrderNotice(msg);
      toast.error(msg);
      return;
    }

    // Build the leg payload once, reused for single-leg submit_order
    // and multi-leg submit_strategy. For multi-leg limit/stop-limit
    // orders, each leg carries its own limit_price (set when the leg
    // was added to the chain); for single-leg, the order-form's global
    // limit_price applies.
    const isMultiLeg = request.legs.length > 1;
    const legPayloads = request.legs.map(leg => {
      const isLong = leg.action.startsWith('Buy');
      const limitPrice = request.orderType === 'market'
        ? undefined
        : isMultiLeg
          ? leg.limitPrice
          : request.limitPrice;
      return {
        leg,
        payload: {
          asset,
          strike: leg.strike,
          option_type: leg.optionType,
          is_long: isLong,
          size: request.qty * leg.qty,
          order_type: request.orderType,
          duration: request.duration,
          limit_price: limitPrice,
          stop_price: request.stopPrice,
        },
      };
    });

    for (const { leg, payload } of legPayloads) {
      if ((request.orderType === 'limit' || request.orderType === 'stop_limit') && !(payload.limit_price != null)) {
        const msg = `Missing limit price for ${leg.symbol} leg.`;
        setOrderNotice(msg);
        toast.error(msg);
        return;
      }
    }

    let submittedOrders: OptionsOrder[] = [];
    let failureReason: string | null = null;

    if (isMultiLeg) {
      // Atomic multi-leg submit. Server holds a per-user lock across
      // precheck + every leg's settlement, and rolls back any filled
      // legs at market if a later one fails. No orphan positions can
      // reach the frontend.
      try {
        const result = await submitStrategy({
          user: wsUser,
          legs: legPayloads.map(p => p.payload),
        });
        submittedOrders = result?.orders ?? [];
      } catch (e: any) {
        failureReason = e.message || 'Unknown error';
      }
    } else {
      // Single-leg: existing path. No atomicity concerns (one leg = no
      // orphan), and submit_order's per-leg gates re-check everything.
      try {
        const order = await submitOrder({ user: wsUser, ...legPayloads[0].payload });
        if (!order) {
          failureReason = `Order for ${legPayloads[0].leg.symbol} returned empty response.`;
        } else if (order.status === 'rejected') {
          const reason = order.rejection_reason || order.last_error || 'unknown';
          failureReason = `${legPayloads[0].leg.symbol} rejected: ${reason}`;
        } else {
          submittedOrders = [order];
        }
      } catch (e: any) {
        failureReason = e.message || 'Unknown error';
      }
    }

    if (failureReason) {
      const prefix = isMultiLeg ? 'Strategy failed' : 'Order failed';
      const msg = `${prefix}: ${failureReason}`;
      setOrderNotice(msg);
      toast.error(msg);
    } else {
      const msg = `Submitted ${submittedOrders.length} order${submittedOrders.length === 1 ? '' : 's'}.`;
      setOrderNotice(msg);
      toast.success(msg);
      setOrderLegs([]);
      setExecutedStrategyAnalysis(null);
      setExecutedStrategyBaseSize(null);
    }

    const [latestOpenOrders, latestHistoryOrders] = await Promise.all([
      getOrders(wsUser, activeOrderStatusFilter),
      getOrders(wsUser, historyOrderStatusFilter),
      refreshPositions(),
    ]);
    if (latestOpenOrders) setOrders(latestOpenOrders.orders);
    if (latestHistoryOrders) setOrderHistory(latestHistoryOrders.orders);
    await refreshChain();
  }, [
    activeOrderStatusFilter,
    agentSolBalance,
    agentWallet,
    asset,
    authenticated,
    getOrders,
    historyOrderStatusFilter,
    refreshChain,
    refreshPositions,
    submitOrder,
    submitStrategy,
    wsUser,
  ]);

  const handleClose = useCallback(async (id: string) => {
    try {
      await closePosition(id);
      toast.success('Position closed.');
    } catch (e: any) {
      toast.error(`Close failed: ${e.message || 'Unknown error'}`);
      return;
    }
    const [latestOpenOrders, latestHistoryOrders] = await Promise.all([
      getOrders(wsUser, activeOrderStatusFilter),
      getOrders(wsUser, historyOrderStatusFilter),
      refreshPositions(),
      refreshChain(),
      refreshTradeHistory(),
    ]);
    if (latestOpenOrders) setOrders(latestOpenOrders.orders);
    if (latestHistoryOrders) setOrderHistory(latestHistoryOrders.orders);
  }, [activeOrderStatusFilter, closePosition, getOrders, historyOrderStatusFilter, refreshChain, refreshPositions, refreshTradeHistory, wsUser]);

  const handleCloseAll = useCallback(async () => {
    if (!wsUser) return;
    let result;
    try {
      result = await closeAllPositions({ user: wsUser });
    } catch (e: any) {
      toast.error(`Close-all failed: ${e.message || 'Unknown error'}`);
      return;
    }
    if (!result) return;
    if (result.failed_count === 0) {
      toast.success(`Closed ${result.closed_count} position${result.closed_count === 1 ? '' : 's'}.`);
    } else if (result.closed_count === 0) {
      const firstReason = result.results.find(r => r.status === 'failed')?.reason ?? 'unknown error';
      toast.error(`No positions closed — ${firstReason}`);
    } else {
      toast.warning(`Closed ${result.closed_count}, ${result.failed_count} failed — check positions table.`);
    }
    const [latestOpenOrders, latestHistoryOrders] = await Promise.all([
      getOrders(wsUser, activeOrderStatusFilter),
      getOrders(wsUser, historyOrderStatusFilter),
      refreshPositions(),
      refreshChain(),
      refreshTradeHistory(),
    ]);
    if (latestOpenOrders) setOrders(latestOpenOrders.orders);
    if (latestHistoryOrders) setOrderHistory(latestHistoryOrders.orders);
  }, [activeOrderStatusFilter, closeAllPositions, getOrders, historyOrderStatusFilter, refreshChain, refreshPositions, refreshTradeHistory, wsUser]);

  const handleCancelOrder = useCallback(async (id: string) => {
    const result = await cancelOrder(id);
    if (result) {
      setOrderNotice('Order cancelled.');
      toast.success('Order cancelled.');
      const [latestOpenOrders, latestHistoryOrders] = await Promise.all([
        getOrders(wsUser, activeOrderStatusFilter),
        getOrders(wsUser, historyOrderStatusFilter),
      ]);
      if (latestOpenOrders) setOrders(latestOpenOrders.orders);
      if (latestHistoryOrders) setOrderHistory(latestHistoryOrders.orders);
    }
  }, [activeOrderStatusFilter, cancelOrder, getOrders, historyOrderStatusFilter, wsUser]);

  const handleAnalyze = useCallback(async (legs: StrategyLeg[]) => {
    return analyzeStrategy(asset, legs);
  }, [asset, analyzeStrategy]);

  const handleExecuteStrategy = useCallback((strategyLegs: StrategyLeg[], analysis: StrategyAnalysis | null) => {
    if (!strategyLegs.length) return;

    const positiveSizes = strategyLegs.map(l => l.size).filter(s => s > 0);
    const baseSize = positiveSizes.length ? Math.min(...positiveSizes) : 1;

    legCounterRef.current += 1;
    const ts = Date.now();
    const mapped: OrderLeg[] = strategyLegs.map((leg, idx) => {
      const quote = quotes.find(q => q.strike === leg.strike && q.option_type === leg.option_type);
      const isBuy = leg.side === 'long';
      const price = quote
        ? (quote.mid || (isBuy ? quote.ask : quote.bid) || 0)
        : 0;

      return {
        id: `strategy-leg-${ts}-${legCounterRef.current}-${idx}`,
        strike: leg.strike,
        optionType: leg.option_type,
        action: isBuy ? 'Buy to Open' : 'Sell to Open',
        qty: Math.max(0.01, Number((leg.size / baseSize).toFixed(4))),
        limitPrice: price,
        symbol: `${asset} ${leg.strike}${leg.option_type === 'call' ? 'C' : 'P'}`,
        marginRequired: quote?.margin_required,
        feePerUnit: quote?.taker_fee_rate != null ? price * quote.taker_fee_rate : undefined,
        bid: quote?.bid,
        ask: quote?.ask,
        mid: quote?.mid,
        iv: quote?.iv,
      };
    });

    setOrderLegs(mapped);
    setExecutedStrategyAnalysis(analysis);
    setExecutedStrategyBaseSize(baseSize);
    setTab('trade');
    const loadMsg = `Loaded ${mapped.length} strategy leg${mapped.length === 1 ? '' : 's'} into Trade.`;
    setOrderNotice(loadMsg);
    toast.info(loadMsg);
  }, [asset, quotes]);

  /* Derived values */
  const activeTab = tab === 'strategies' ? 'strategy' : (tab === 'portfolio' ? 'portfolio' : tab);
  const positionsReset = clamp(hasPositions ? 140 : 60, positionsMin, positionsMax);

  /* ── Stable refs for layout bounds (so splitter callbacks don't change every render) ── */
  const posLayoutRef = useRef({ min: positionsMin, max: positionsMax, reset: positionsReset });
  posLayoutRef.current = { min: positionsMin, max: positionsMax, reset: positionsReset };

  const handlePosSplitDelta = useCallback((d: number) => {
    setPositionsH(h => {
      const { min, max } = posLayoutRef.current;
      return clamp(h - d, min, max);
    });
  }, []);
  const handlePosSplitReset = useCallback(() => {
    setPositionsH(posLayoutRef.current.reset);
  }, []);
  const handleRightSplitDelta = useCallback((d: number) => {
    setRightW(w => clamp(w - d, rightMin, rightMax));
  }, [rightMax]);
  const handleRightSplitReset = useCallback(() => setRightW(340), []);
  const handleChartSplitDelta = useCallback((d: number) => {
    setChartH(h => clamp(h + d, 120, 400));
  }, []);
  const handleChartSplitReset = useCallback(() => setChartH(260), []);

  const totalUnrealizedPnl = useMemo(() => positions.reduce((s, p) => s + p.unrealized_pnl, 0), [positions]);
  const totalRealizedPnl = useMemo(() => tradeHistory.reduce((s, t) => s + t.realized_pnl, 0), [tradeHistory]);
  const grossExposure = useMemo(() => positions.reduce((s, p) => s + Math.abs(p.current_mark * p.size), 0), [positions]);
  const netFundingCarry = useMemo(() => positions.reduce((s, p) => s + p.accumulated_funding, 0), [positions]);
  const marginUsagePct = useMemo(() => {
    const eq = accountBalance?.equity ?? 0;
    if (eq <= 0) return 0;
    return ((accountBalance?.marginLocked ?? 0) / eq) * 100;
  }, [accountBalance]);
  const wins = useMemo(() => tradeHistory.filter(t => t.realized_pnl > 0).length, [tradeHistory]);
  const closedTrades = tradeHistory.length;
  const winRate = closedTrades > 0 ? (wins / closedTrades) * 100 : 0;

  useEffect(() => {
    if (!accountBalance) return;
    // Never record a zero-equity point unless we already have real data —
    // avoids the 0→peak→0 artefact caused by the initial balance load.
    if (accountBalance.equity <= 0) return;
    setPortfolioSeries(prev => {
      const now = Date.now();
      const THROTTLE_MS = 30_000; // one point per 30 s max
      const last = prev[prev.length - 1];
      if (last && now - last.t < THROTTLE_MS) {
        // Update the last point in-place (keeps the line smooth during the window)
        return [
          ...prev.slice(0, -1),
          { t: last.t, equity: accountBalance.equity, pnl: totalUnrealizedPnl + totalRealizedPnl },
        ];
      }
      return [...prev, {
        t: now,
        equity: accountBalance.equity,
        pnl: totalUnrealizedPnl + totalRealizedPnl,
      }].slice(-120); // keep last 120 points (~1 hour at 30s intervals)
    });
  }, [accountBalance?.equity, totalUnrealizedPnl, totalRealizedPnl]);

  // Show a persistent Sonner warning once when agent wallet SOL drops below threshold.
  const solToastShownRef = useRef(false);
  useEffect(() => {
    if (!agentWallet || agentSolBalance === null) return;
    if (agentSolBalance < 0.001) {
      if (!solToastShownRef.current) {
        solToastShownRef.current = true;
        toast.warning(
          'Agent wallet has no SOL for gas — order placement is disabled. Deposit SOL to continue trading.',
          {
            duration: 12000,
            action: { label: 'Deposit SOL', onClick: () => setDepositOpen(true) },
          },
        );
      }
    } else {
      // Reset so the toast can fire again if balance dips below threshold later
      solToastShownRef.current = false;
    }
  }, [agentSolBalance, agentWallet]);

  const chartSeries = useMemo(() => {
    if (portfolioSeries.length > 1) return portfolioSeries;
    return [{
      t: Date.now(),
      equity: accountBalance?.equity ?? 0,
      pnl: totalUnrealizedPnl + totalRealizedPnl,
    }];
  }, [portfolioSeries, accountBalance?.equity, totalUnrealizedPnl, totalRealizedPnl]);

  const chartData = useMemo(
    () => chartSeries.map(p => ({
      time: new Date(p.t).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' }),
      value: portfolioSeriesMetric === 'equity' ? p.equity : p.pnl,
    })),
    [chartSeries, portfolioSeriesMetric],
  );

  return (
    <div style={{
      display: 'flex', flexDirection: 'column',
      height: '100dvh', minHeight: '100vh', overflow: 'hidden',
      background: BG, color: WHITE, fontFamily: MONO,
    }}>

      {/* ── 1. Header ── */}
      <TradeHeader
        activeTab={activeTab}
        onTabChange={setTab}
        walletAddress={masterWallet || agentWallet}
        privyReady={ready}
        agentWalletRegistering={agentWalletRegistering}
        equity={accountBalance?.equity ?? null}
        withdrawable={accountBalance?.withdrawable ?? null}
        onConnectWallet={handleWalletAction}
      />

      {!wsConnected && (
        <div style={{
          background: 'rgba(255,160,0,0.08)', borderBottom: '1px solid rgba(255,160,0,0.24)',
          padding: '3px 14px', fontSize: 11, color: '#ffa000', flexShrink: 0, letterSpacing: '0.05em',
        }}>
          ⚠ Connecting to live data… prices may be stale
        </div>
      )}

      {ws?.is_halted && (
        <div style={{
          background: 'rgba(255,99,120,0.10)', borderBottom: '1px solid rgba(255,99,120,0.32)',
          padding: '4px 14px', fontSize: 11, color: '#ff6378', flexShrink: 0, letterSpacing: '0.05em',
        }}>
          ⛔ Trading halted{ws.halt_reasons?.length ? ` — ${ws.halt_reasons.join(', ')}` : ''}. New orders will be rejected until the circuit clears.
        </div>
      )}

      {accountBalance?.marginState && accountBalance.marginState !== 'normal' && (
        <div style={{
          background: 'rgba(255,160,0,0.08)', borderBottom: '1px solid rgba(255,160,0,0.24)',
          padding: '4px 14px', fontSize: 11, color: '#ffa000', flexShrink: 0, letterSpacing: '0.05em',
        }}>
          ⚠ Account state: {accountBalance.marginState.toUpperCase().replace(/_/g, ' ')} — only close-only orders accepted.
        </div>
      )}

      {error && (
        <div style={{
          background: 'rgba(255,99,120,0.08)', borderBottom: '1px solid rgba(255,99,120,0.24)',
          padding: '3px 14px', fontSize: 11, color: RED, flexShrink: 0, letterSpacing: '0.05em',
        }}>
          ERROR: {error}
        </div>
      )}

      {/* ═══════════ TRADE TAB ═══════════ */}
      {activeTab === 'trade' && showRightPanel && (
        /* ── DESKTOP LAYOUT: Chain+Positions | Splitter | Chart+Order ── */
        <div style={{ display: 'flex', flex: 1, minHeight: 0, overflow: 'hidden' }}>
          <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
            <div style={{ flex: '0 1 auto', minHeight: 200, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
              <OptionChainPanel
                quotes={quotes} spot={spot} strikes={strikes} spread={spread}
                strikeCount={chainStrikeCount} period={chainPeriod} asset={asset}
                positions={positions} loading={chainLoading}
                onSpreadChange={setSpread} onStrikeCountChange={setChainStrikeCount}
                onPeriodChange={setChainPeriod} onAssetChange={handleAssetChange}
                onAddLeg={handleAddLeg}
              />
            </div>

            {/* Positions (same width as chain) */}
            <Splitter
              dir="v"
              onDelta={d => setPositionsH(h => clamp(h - d, positionsMin, positionsMax))}
              onReset={() => setPositionsH(positionsReset)}
            />
            <div style={{
              flex: `1 0 ${effectivePositionsH}px`,
              minHeight: positionsMin,
              overflow: 'hidden',
            }}>
              <PositionsPanel
                positions={positions}
                greeks={greeks}
                orders={orders}
                onClose={handleClose}
                onCloseAll={handleCloseAll}
                onCancelOrder={handleCancelOrder}
                asset={asset}
              />
            </div>
          </div>
          <Splitter dir="h" onDelta={handleRightSplitDelta} onReset={handleRightSplitReset} />
          <div style={{
            width: effectiveRightW, minWidth: rightMin, maxWidth: rightMax,
            flexShrink: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden',
          }}>
            <div style={{ height: chartH, minHeight: 120, maxHeight: 400, flexShrink: 0, overflow: 'hidden' }}>
              <ChartPanel symbol={`${asset}/USD`} />
            </div>
            <Splitter dir="v" onDelta={handleChartSplitDelta} onReset={handleChartSplitReset} />
            <div style={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
              <OrderPanel
                legs={orderLegs} onRemoveLeg={handleRemoveLeg} onSubmit={handleSubmitOrder}
                orders={orders} onCancelOrder={handleCancelOrder} orderNotice={orderNotice}
                spot={spot} greeks={greeks} hedge={hedge} positions={positions}
                fundingCountdown={countdown} user={wsUser} asset={asset}
                balance={accountBalance?.cashBalance ?? null}
                walletConnected={walletConnected}
                agentWalletAddress={agentWallet}
                agentSolBalance={agentSolBalance}
                strategyAnalysis={executedStrategyAnalysis}
                strategyBaseSize={executedStrategyBaseSize}
                onPrecheck={precheckBatch}
                onDeposit={() => setDepositOpen(true)}
                onWithdraw={() => setWithdrawOpen(true)}
              />
            </div>
          </div>
        </div>
      )}

      {activeTab === 'trade' && !showRightPanel && (
        /* ── MOBILE/TABLET: Vertical stack — Chain → Order → Positions ── */
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', overflowX: 'hidden' }}>
          {/* Option Chain — compact height */}
          <div style={{ height: isMobile ? 320 : 380, minHeight: 260, overflow: 'hidden', display: 'flex', flexDirection: 'column' }}>
            <OptionChainPanel
              quotes={quotes} spot={spot} strikes={strikes} spread={spread}
              strikeCount={chainStrikeCount} period={chainPeriod} asset={asset}
              positions={positions} loading={chainLoading}
              onSpreadChange={setSpread} onStrikeCountChange={setChainStrikeCount}
              onPeriodChange={setChainPeriod} onAssetChange={handleAssetChange}
              onAddLeg={handleAddLeg}
            />
          </div>

          {/* Order Panel */}
          <div style={{ borderTop: `1px solid ${LINE}` }}>
            <OrderPanel
              legs={orderLegs} onRemoveLeg={handleRemoveLeg} onSubmit={handleSubmitOrder}
              orders={orders} onCancelOrder={handleCancelOrder} orderNotice={orderNotice}
              spot={spot} greeks={greeks} hedge={hedge} positions={positions}
              fundingCountdown={countdown} user={wsUser} asset={asset}
              balance={accountBalance?.cashBalance ?? null}
              walletConnected={walletConnected}
              agentWalletAddress={agentWallet}
              agentSolBalance={agentSolBalance}
              strategyAnalysis={executedStrategyAnalysis}
              strategyBaseSize={executedStrategyBaseSize}
              onPrecheck={precheckBatch}
              onDeposit={() => setDepositOpen(true)}
              onWithdraw={() => setWithdrawOpen(true)}
            />
          </div>

          {/* Positions */}
          <div style={{ borderTop: `1px solid ${LINE}`, minHeight: hasPositions ? 120 : 60 }}>
            <PositionsPanel
              positions={positions}
              greeks={greeks}
              orders={orders}
              onClose={handleClose}
              onCloseAll={handleCloseAll}
              onCancelOrder={handleCancelOrder}
              asset={asset}
            />
          </div>
        </div>
      )}

      {/* ═══════════ STRATEGY TAB ═══════════ */}
      {activeTab === 'strategy' && (
        <div style={{
          flex: 1, background: BG,
          padding: showRightPanel ? '14px 16px' : '8px',
          overflow: showRightPanel ? 'hidden' : 'auto',
        }}>
          <div style={{
            width: '100%',
            height: showRightPanel ? '100%' : 'auto',
            minHeight: showRightPanel ? undefined : 'calc(100vh - 100px)',
            border: `1px solid ${LINE}`, borderRadius: 4,
            overflow: showRightPanel ? 'hidden' : 'visible',
            display: 'flex',
          }}>
            <StrategyBuilder
              spot={spot}
              strikes={strikes}
              asset={asset}
              onAssetChange={handleAssetChange}
              onAnalyze={handleAnalyze}
              onExecuteStrategy={handleExecuteStrategy}
              balance={accountBalance?.cashBalance ?? null}
            />
          </div>
        </div>
      )}

      {/* ═══════════ PORTFOLIO TAB ═══════════ */}
      {activeTab === 'portfolio' && (
        <div style={{
          flex: 1,
          minHeight: 0,
          background: BG,
          overflowY: 'auto',
          padding: isMobile ? '12px' : '14px 16px',
          display: 'flex',
          flexDirection: 'column',
          gap: 12,
        }}>
          {/* Meaningful summary metrics */}
          <div style={{
            display: 'grid',
            gridTemplateColumns: isMobile ? '1fr 1fr' : 'repeat(4, 1fr)',
            gap: 10,
          }}>
            {[
              { label: 'Total Equity', value: fmtPrice(accountBalance?.equity ?? 0), color: WHITE },
              { label: 'Unrealized P&L', value: `${totalUnrealizedPnl >= 0 ? '+' : ''}${fmtPrice(totalUnrealizedPnl)}`, color: totalUnrealizedPnl >= 0 ? GREEN : RED },
              { label: 'Margin Usage', value: `${marginUsagePct.toFixed(2)}%`, color: marginUsagePct > 70 ? RED : marginUsagePct > 40 ? '#f5a623' : GREEN },
              { label: 'Open Positions', value: String(positions.length), color: WHITE },
            ].map(({ label, value, color }) => (
              <div key={label} style={{ padding: '12px 14px', border: `1px solid ${LINE}`, borderRadius: 4, background: SURFACE }}>
                <div style={{ fontSize: 10, color: DIM, letterSpacing: '0.06em', marginBottom: 6 }}>{label}</div>
                <div style={{ fontSize: 20, color, fontWeight: 700 }}>{value}</div>
              </div>
            ))}
          </div>

          {/* Overview + performance chart (inspired, not copied) */}
          <div style={{
            display: 'grid',
            gridTemplateColumns: (isMobile || isTablet) ? '1fr' : 'minmax(320px, 1fr) minmax(320px, 1fr)',
            gap: 12,
          }}>
            <div style={{ border: `1px solid ${LINE}`, borderRadius: 4, background: BG, overflow: 'hidden' }}>
              <div style={{ padding: '10px 12px', borderBottom: `1px solid ${LINE}`, fontSize: 11, fontWeight: 700, letterSpacing: '0.06em' }}>
                PORTFOLIO OVERVIEW
              </div>
              <div style={{ padding: '10px 12px', display: 'grid', gap: 8, fontSize: 12 }}>
                {[
                  { k: 'Cash Balance', v: fmtPrice(accountBalance?.cashBalance ?? 0), c: WHITE },
                  { k: 'Withdrawable', v: fmtPrice(accountBalance?.withdrawable ?? 0), c: GREEN },
                  { k: 'Margin Locked', v: fmtPrice(accountBalance?.marginLocked ?? 0), c: '#f5a623' },
                  { k: 'Realized P&L', v: `${totalRealizedPnl >= 0 ? '+' : ''}${fmtPrice(totalRealizedPnl)}`, c: totalRealizedPnl >= 0 ? GREEN : RED },
                  { k: 'Net Funding Carry', v: `${netFundingCarry >= 0 ? '+' : ''}${fmtPrice(netFundingCarry)}`, c: netFundingCarry >= 0 ? RED : GREEN },
                  { k: 'Gross Exposure', v: fmtPrice(grossExposure), c: WHITE },
                  { k: 'Open Orders', v: String(orders.length), c: WHITE },
                  { k: 'Trade Win Rate', v: `${winRate.toFixed(1)}%`, c: winRate >= 50 ? GREEN : RED },
                ].map(row => (
                  <div key={row.k} style={{ display: 'flex', justifyContent: 'space-between', borderBottom: `1px dashed ${LINE}`, paddingBottom: 4 }}>
                    <span style={{ color: DIM }}>{row.k}</span>
                    <span style={{ color: row.c, fontWeight: 700 }}>{row.v}</span>
                  </div>
                ))}
              </div>
            </div>

            <div style={{ border: `1px solid ${LINE}`, borderRadius: 4, background: BG, overflow: 'hidden' }}>
              <div style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '10px 12px', borderBottom: `1px solid ${LINE}`,
              }}>
                <div style={{ display: 'flex', gap: 8 }}>
                  {([
                    { key: 'equity', label: 'Total Equity' },
                    { key: 'pnl', label: 'P&L' },
                  ] as const).map(s => (
                    <button
                      key={s.key}
                      onClick={() => setPortfolioSeriesMetric(s.key)}
                      style={{
                        border: 'none', background: 'transparent', cursor: 'pointer',
                        color: portfolioSeriesMetric === s.key ? WHITE : DIM,
                        borderBottom: portfolioSeriesMetric === s.key ? `2px solid ${GREEN}` : '2px solid transparent',
                        fontFamily: MONO, fontSize: 11, padding: '2px 0',
                      }}
                    >
                      {s.label}
                    </button>
                  ))}
                </div>
                <span style={{ fontSize: 10, color: DIM }}>{walletConnected ? 'Live Snapshot' : 'Connect wallet for account data'}</span>
              </div>

              <div style={{ height: 220, padding: '10px 0' }}>
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={chartData} margin={{ top: 4, right: 12, bottom: 4, left: 12 }}>
                    <defs>
                      <linearGradient id="portfolioFill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor={GREEN} stopOpacity={0.25} />
                        <stop offset="100%" stopColor={GREEN} stopOpacity={0.02} />
                      </linearGradient>
                    </defs>
                    <XAxis dataKey="time" tick={{ fontSize: 9, fill: DIM, fontFamily: MONO }} axisLine={{ stroke: LINE }} tickLine={false} />
                    <YAxis tick={{ fontSize: 9, fill: DIM, fontFamily: MONO }} axisLine={{ stroke: LINE }} tickLine={false} width={50}
                      tickFormatter={(v: number) => v >= 1000 ? `$${(v / 1000).toFixed(1)}k` : `$${v.toFixed(2)}`} />
                    <Tooltip
                      contentStyle={{ background: SURFACE, border: `1px solid ${LINE}`, borderRadius: 4, fontFamily: MONO, fontSize: 11 }}
                      labelStyle={{ color: DIM, fontSize: 10 }}
                      formatter={(v: number) => [`$${v.toFixed(2)}`, portfolioSeriesMetric === 'equity' ? 'Equity' : 'P&L']}
                    />
                    <Area type="monotone" dataKey="value" stroke={GREEN} strokeWidth={1.6} fill="url(#portfolioFill)" dot={false} activeDot={{ r: 3, fill: GREEN }} />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>

          <div style={{ border: `1px solid ${LINE}`, borderRadius: 4, overflow: 'hidden', background: BG }}>
            <div style={{
              display: 'flex',
              gap: 6,
              flexWrap: 'wrap',
              padding: 6,
              background: SURFACE,
              borderBottom: `1px solid ${LINE}`,
            }}>
              {([
                { key: 'positions', label: 'Positions' },
                { key: 'orders', label: 'Order History' },
                { key: 'trades', label: 'Trade History' },
              ] as const).map(tabItem => {
                const active = portfolioView === tabItem.key;
                return (
                  <button
                    key={tabItem.key}
                    onClick={() => setPortfolioView(tabItem.key)}
                    style={{
                      border: 'none',
                      background: active ? BG : 'transparent',
                      color: active ? WHITE : DIM,
                      borderBottom: active ? `2px solid ${GREEN}` : '2px solid transparent',
                      borderRadius: 3,
                      fontFamily: MONO,
                      fontSize: 11,
                      letterSpacing: '0.04em',
                      padding: '8px 10px',
                      cursor: 'pointer',
                    }}
                  >
                    {tabItem.label}
                  </button>
                );
              })}
            </div>

            {portfolioView === 'positions' && (
              <>
                {!walletConnected ? (
                  <div style={{ padding: 20, color: WHITE, fontFamily: MONO, fontSize: 16 }}>Please connect your wallet</div>
                ) : positions.length === 0 ? (
                  <div style={{ padding: 20, color: DIM, fontFamily: MONO, fontSize: 12, letterSpacing: '0.06em' }}>NO OPEN POSITIONS</div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
                    <thead>
                      <tr style={{ background: SURFACE }}>
                        {['Symbol', 'Side', 'Size', 'Mark', 'Unrealized P&L', 'Delta', 'Funding'].map(h => (
                          <th key={h} style={{ padding: '8px 10px', textAlign: h === 'Symbol' ? 'left' : 'right', fontSize: 10, color: DIM, borderBottom: `1px solid ${LINE}` }}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {positions.map((p, i) => (
                        <tr key={p.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${LINE}` }}>
                          <td style={{ padding: '7px 10px', color: WHITE, fontWeight: 700 }}>{p.asset} {p.option_type === 'call' ? 'C' : 'P'}{p.strike.toLocaleString()}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: p.is_long ? GREEN : RED }}>{p.is_long ? 'LONG' : 'SHORT'}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: WHITE }}>{p.size.toFixed(2)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: WHITE }}>{fmtPrice(p.current_mark)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: p.unrealized_pnl >= 0 ? GREEN : RED }}>{p.unrealized_pnl >= 0 ? '+' : ''}{fmtPrice(p.unrealized_pnl)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{fmtGreek(p.delta)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{fmtPrice(p.accumulated_funding)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}

            {portfolioView === 'orders' && (
              <>
                {!walletConnected ? (
                  <div style={{ padding: 20, color: WHITE, fontFamily: MONO, fontSize: 16 }}>Please connect your wallet</div>
                ) : (orders.length + orderHistory.length) === 0 ? (
                  <div style={{ padding: 20, color: DIM, fontFamily: MONO, fontSize: 12, letterSpacing: '0.06em' }}>NO ORDERS</div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
                    <thead>
                      <tr style={{ background: SURFACE }}>
                        {['Symbol', 'Type', 'Side', 'Size', 'Status', 'Updated'].map(h => (
                          <th key={h} style={{ padding: '8px 10px', textAlign: h === 'Symbol' ? 'left' : 'right', fontSize: 10, color: DIM, borderBottom: `1px solid ${LINE}` }}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {[...orders, ...orderHistory].slice(0, 40).map((o, i) => (
                        <tr key={o.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${LINE}` }}>
                          <td style={{ padding: '7px 10px', color: WHITE, fontWeight: 700 }}>{o.asset} {o.option_type === 'call' ? 'C' : 'P'}{o.strike.toLocaleString()}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{o.order_type.toUpperCase()}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: o.is_long ? GREEN : RED }}>{o.is_long ? 'BUY' : 'SELL'}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: WHITE }}>{o.size.toFixed(2)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{o.status.toUpperCase()}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{fmtTs(o.updated_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}

            {portfolioView === 'trades' && (
              <>
                {!walletConnected ? (
                  <div style={{ padding: 20, color: WHITE, fontFamily: MONO, fontSize: 16 }}>Please connect your wallet</div>
                ) : tradeHistory.length === 0 ? (
                  <div style={{ padding: 20, color: DIM, fontFamily: MONO, fontSize: 12, letterSpacing: '0.06em' }}>NO TRADE HISTORY</div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontFamily: MONO, fontSize: 12 }}>
                    <thead>
                      <tr style={{ background: SURFACE }}>
                        {['Symbol', 'Side', 'Size', 'Entry', 'Realized P&L', 'Closed'].map(h => (
                          <th key={h} style={{ padding: '8px 10px', textAlign: h === 'Symbol' ? 'left' : 'right', fontSize: 10, color: DIM, borderBottom: `1px solid ${LINE}` }}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {tradeHistory.slice(0, 40).map((t, i) => (
                        <tr key={t.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${LINE}` }}>
                          <td style={{ padding: '7px 10px', color: WHITE, fontWeight: 700 }}>{t.asset} {t.option_type === 'call' ? 'C' : 'P'}{t.strike.toLocaleString()}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: t.is_long ? GREEN : RED }}>{t.is_long ? 'LONG' : 'SHORT'}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: WHITE }}>{t.size.toFixed(2)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{fmtPrice(t.entry_mark)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: t.realized_pnl >= 0 ? GREEN : RED }}>{t.realized_pnl >= 0 ? '+' : ''}{fmtPrice(t.realized_pnl)}</td>
                          <td style={{ padding: '7px 10px', textAlign: 'right', color: DIM }}>{fmtTs(t.closed_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}

          </div>
        </div>
      )}

      {/* ── Footer ── */}
      <footer style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        height: 22, padding: '0 14px', flexShrink: 0,
        background: BG, borderTop: `1px solid ${LINE}`,
        fontFamily: MONO, fontSize: 10, color: DIM, letterSpacing: '0.02em',
        whiteSpace: 'nowrap', overflow: 'hidden',
      }}>
        <span>&copy; {new Date().getFullYear()} Perennia Protocol. All rights reserved.</span>
        <span>Version-beta</span>
      </footer>

      {/* Deposit / Withdraw dialogs */}
      <DepositDialog
        open={depositOpen}
        onClose={() => setDepositOpen(false)}
        userId={agentWallet ?? ''}
        masterWallet={masterWallet ?? ''}
        agentWallet={agentWallet ?? ''}
        onSuccess={async () => { await refreshBalance(); void refreshSolBalance(); }}
      />
      <WithdrawDialog
        open={withdrawOpen}
        onClose={() => setWithdrawOpen(false)}
        userId={agentWallet ?? ''}
        masterWallet={masterWallet ?? ''}
        withdrawable={accountBalance?.withdrawable ?? 0}
        usdpMint={usdpMint}
        onSuccess={refreshBalance}
      />
    </div>
  );
}
