import React, { useState, useMemo, useCallback, useEffect } from 'react';
import { toast } from 'sonner';
import { X, Copy, Check } from 'lucide-react';
import { Line, XAxis, YAxis, Tooltip, ReferenceLine, ResponsiveContainer, Area, AreaChart } from 'recharts';
import { fmtPrice, fmtGreek, fmtCountdown } from '../lib/format';
import Select from './Select';
import ConfirmDialog, { shouldSkipConfirm } from './ConfirmDialog';
import type {
  OrderDuration,
  OrderType,
  OptionsOrder,
  PortfolioGreeks,
  HedgeStatus,
  Position,
  StrategyAnalysis,
  Trade,
} from '../lib/types';
import { fetchJSON } from '../lib/api';
import { useTheme } from '../ThemeContext';

export interface OrderLeg {
  id: string;
  strike: number;
  optionType: 'call' | 'put';
  action: 'Buy to Open' | 'Sell to Open' | 'Buy to Close' | 'Sell to Close';
  qty: number;
  limitPrice: number;
  symbol: string;
  // quote context — populated from the chain when the leg is created
  marginRequired?: number;
  feePerUnit?: number;
  bid?: number;
  ask?: number;
  mid?: number;
  iv?: number;
}

export interface PrecheckBatchParams {
  user: string;
  legs: Array<{
    asset: string;
    strike: number;
    option_type: string;
    is_long: boolean;
    size: number;
    order_type: OrderType;
    duration: OrderDuration;
    limit_price?: number;
    stop_price?: number;
  }>;
}

export interface PrecheckBatchResult {
  ok: boolean;
  reason: string | null;
  total_margin_required: number;
  free_margin: number;
}

interface Props {
  legs: OrderLeg[];
  onRemoveLeg: (id: string) => void;
  onSubmit: (request: SubmitOrderRequest) => void;
  orders: OptionsOrder[];
  onCancelOrder: (orderId: string) => void;
  orderNotice?: string | null;
  spot: number;
  greeks: PortfolioGreeks;
  hedge: HedgeStatus;
  positions: Position[];
  fundingCountdown: number;
  user?: string;
  asset: string;
  balance?: number | null;
  walletConnected?: boolean;
  agentWalletAddress?: string | null;
  agentSolBalance?: number | null;
  strategyAnalysis?: StrategyAnalysis | null;
  strategyBaseSize?: number | null;
  onPrecheck?: (params: PrecheckBatchParams) => Promise<PrecheckBatchResult>;
  onDeposit?: () => void;
  onWithdraw?: () => void;
}

export interface SubmitOrderRequest {
  legs: OrderLeg[];
  orderType: OrderType;
  duration: OrderDuration;
  limitPrice?: number;
  stopPrice?: number;
  qty: number;
}

const ORDER_TYPES: Array<{ label: string; value: OrderType }> = [
  { label: 'Limit', value: 'limit' },
  { label: 'Market', value: 'market' },
  { label: 'Stop', value: 'stop' },
  { label: 'Stop Limit', value: 'stop_limit' },
];
const DURATIONS: OrderDuration[] = ['GTC', 'Day', 'IOC', 'FOK'];
type InfoTab = 'payoff' | 'greeks' | 'trades';

const API = '/api';

async function fetchTrades(user: string, signal: AbortSignal): Promise<Trade[]> {
  const params = new URLSearchParams({ user });
  try {
    const data = await fetchJSON<{ trades?: Trade[] }>(`${API}/trades?${params}`, { signal });
    return data.trades ?? [];
  } catch {
    return [];
  }
}

interface OptionsConfig {
  max_size_per_position: number;
  max_positions_per_user: number;
}

let optionsConfigPromise: Promise<OptionsConfig> | null = null;
function fetchOptionsConfig(): Promise<OptionsConfig> {
  if (!optionsConfigPromise) {
    optionsConfigPromise = fetchJSON<OptionsConfig>(`${API}/options/config`).catch((err) => {
      optionsConfigPromise = null;
      throw err;
    });
  }
  return optionsConfigPromise;
}

function fmtTs(ts: number | null): string {
  if (!ts) return '--';
  return new Date(ts * 1000).toLocaleDateString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

function AgentWalletLabel({ address, dim, gray, accent, mono }: {
  address: string; dim: string; gray: string; accent: string; mono: string;
}) {
  const [copied, setCopied] = useState(false);
  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(address).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [address]);

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 5, marginBottom: 4 }}>
      <span style={{ fontSize: 11, color: dim, letterSpacing: '0.06em', fontFamily: mono }}>AGENT</span>
      <span style={{ fontSize: 11, color: gray, fontFamily: mono, fontWeight: 700 }}>
        {address.slice(0, 4)}…{address.slice(-4)}
      </span>
      <button
        onClick={handleCopy}
        title="Copy agent wallet address"
        style={{
          display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
          background: 'transparent', border: 'none', padding: 0, cursor: 'pointer',
          color: copied ? accent : dim, transition: 'color 0.15s',
        }}
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

const OrderPanel = React.memo(function OrderPanel({
  legs, onRemoveLeg, onSubmit, orders, onCancelOrder, orderNotice, spot, greeks, hedge, positions, fundingCountdown, user, asset,
  balance, walletConnected, agentWalletAddress, agentSolBalance, strategyAnalysis, strategyBaseSize, onPrecheck, onDeposit, onWithdraw,
}: Props) {
  const { t: { BG, SURFACE, PANEL, BORDER, BORDER2, WHITE, GRAY, DIM, ACCENT, GREEN, GREEN_BG, GREEN_DIM, RED, RED_BG, HIGHLIGHT, CYAN, PURPLE, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const [side, setSide] = useState<'buy' | 'sell'>('buy');
  const [orderType, setOrderType] = useState<OrderType>('market');
  const [limitPrice, setLimitPrice] = useState('');
  const [stopPrice, setStopPrice] = useState('');
  const [amount, setAmount] = useState('');  // dollar amount the user wants to spend
  const [duration, setDuration] = useState<OrderDuration>('GTC');
  const [infoTab, setInfoTab] = useState<InfoTab>('payoff');
  const [trades, setTrades] = useState<Trade[]>([]);
  const [tradesLoading, setTradesLoading] = useState(false);
  const [optionsConfig, setOptionsConfig] = useState<OptionsConfig | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchOptionsConfig()
      .then((cfg) => { if (!cancelled) setOptionsConfig(cfg); })
      .catch(() => {});
    return () => { cancelled = true; };
  }, []);

  const natural = legs.reduce((s, l) => s + (l.action.startsWith('Sell') ? l.limitPrice : -l.limitPrice), 0);
  const primaryLeg = legs[0];
  const isBuy = primaryLeg ? primaryLeg.action.startsWith('Buy') : side === 'buy';
  const askPrice = primaryLeg ? primaryLeg.limitPrice : 0;

  // Convert dollar amount → contract qty using margin/premium per unit
  const marginPerUnit = useMemo(() => {
    if (!legs.length) return 0;
    const fromMargin = legs.reduce((s, l) => s + (l.marginRequired ?? 0) * l.qty, 0);
    if (fromMargin > 0) return fromMargin;
    return legs.reduce((s, l) => s + Math.max(l.mid ?? 0, l.limitPrice ?? 0) * l.qty, 0);
  }, [legs]);
  const dollarAmount = parseFloat(amount) || 0;
  const qty = marginPerUnit > 0 ? Math.floor((dollarAmount / marginPerUnit) * 100) / 100 : dollarAmount;

  /* ── Real margin from per-leg margin_required (per-unit × size) ── */
  const totalMargin = useMemo(() => {
    if (!legs.length) return null;
    const hasMarginData = legs.some(l => l.marginRequired != null);
    if (!hasMarginData) return null;
    return legs.reduce((s, l) => {
      const perUnit = l.marginRequired ?? 0;
      return s + perUnit * l.qty * qty;
    }, 0);
  }, [legs, qty]);

  /* ── Real fee: feePerUnit is already (price × TAKER_FEE_RATE) ── */
  const totalFee = useMemo(() => {
    if (!legs.length) return null;
    const hasFeeData = legs.some(l => l.feePerUnit != null);
    if (!hasFeeData) return null;
    return legs.reduce((s, l) => {
      const perUnit = l.feePerUnit ?? 0;
      return s + perUnit * l.qty * qty;
    }, 0);
  }, [legs, qty]);

  const maxCost = qty * (parseFloat(limitPrice) || Math.abs(natural));
  const totalHourly = positions.reduce((s, p) => s + Math.abs(p.theta * p.size * (p.is_long ? 1 : -1)), 0);
  const fundingPct = Math.max(0, Math.min(100, ((3600 - fundingCountdown) / 3600) * 100));

  /* ── Order validation warnings ── */
  const marginExceedsBalance = totalMargin != null && balance != null && totalMargin > balance;
  const zeroSize = !(qty > 0);
  const missingLimitPrice = (orderType === 'limit' || orderType === 'stop_limit') && limitPrice === '';
  const missingStopPrice = (orderType === 'stop' || orderType === 'stop_limit') && stopPrice === '';
  const noLegs = !legs.length;
  // noGas: agent wallet known (not null) and has < 0.001 SOL — not enough to pay on-chain fees
  const noGas = agentSolBalance !== null && agentSolBalance !== undefined && agentSolBalance < 0.001;
  // Each leg submits an order with size = qty * leg.qty — cap qty so no leg exceeds the server-side position limit.
  const maxLegMultiplier = legs.length ? Math.max(...legs.map(l => l.qty || 1)) : 1;
  const maxQtyPerOrder = optionsConfig
    ? optionsConfig.max_size_per_position / maxLegMultiplier
    : null;
  const exceedsPositionLimit = maxQtyPerOrder != null && qty > maxQtyPerOrder;

  /* ── Pre-trade precheck ──
   * Mirrors the server's batch precheck (margin, OI, delta, hedge depth)
   * reactively so the user sees gating failures *before* clicking. Two
   * scenarios this prevents:
   *   - Multi-leg: leg 1 fills, leg 2 rejected for margin → orphan position
   *     the frontend rollback can't undo.
   *   - Any order: hedge attempt fails 3× → 60s global halt blocks everyone.
   *     Letting the user see "insufficient SOL perp liquidity" pre-trade
   *     means they pick a different size/asset and the halt never arms.
   */
  const [precheck, setPrecheck] = useState<PrecheckBatchResult | null>(null);
  const [precheckPending, setPrecheckPending] = useState(false);

  const canPrecheck =
    !!onPrecheck && !!user && legs.length >= 1 && qty > 0 &&
    !missingLimitPrice && !missingStopPrice;

  useEffect(() => {
    if (!canPrecheck || !onPrecheck || !user) {
      setPrecheck(null);
      setPrecheckPending(false);
      return;
    }

    let cancelled = false;
    const stopPriceNum = stopPrice !== '' ? parseFloat(stopPrice) : undefined;
    const timer = setTimeout(async () => {
      setPrecheckPending(true);
      try {
        const result = await onPrecheck({
          user,
          legs: legs.map(leg => ({
            asset,
            strike: leg.strike,
            option_type: leg.optionType,
            is_long: leg.action.startsWith('Buy'),
            size: qty * leg.qty,
            order_type: orderType,
            duration,
            limit_price: orderType === 'market' ? undefined : leg.limitPrice,
            stop_price: stopPriceNum,
          })),
        });
        if (!cancelled) setPrecheck(result);
      } catch {
        // Network/auth error — fall back to letting submit-time precheck
        // handle it rather than blocking the user on a transient failure.
        if (!cancelled) setPrecheck(null);
      } finally {
        if (!cancelled) setPrecheckPending(false);
      }
    }, 400);

    return () => { cancelled = true; clearTimeout(timer); };
  }, [canPrecheck, onPrecheck, user, asset, legs, qty, orderType, duration, stopPrice]);

  const precheckFailed = !!precheck && !precheck.ok;
  const orderBlocked = noLegs || zeroSize || marginExceedsBalance || missingLimitPrice || missingStopPrice || noGas || exceedsPositionLimit || precheckFailed;

  /* ── Trade history fetch ── */
  const fetchTradesData = useCallback(() => {
    if (!user) return;
    const ctrl = new AbortController();
    setTradesLoading(true);
    fetchTrades(user, ctrl.signal)
      .then(setTrades)
      .catch(() => {})
      .finally(() => setTradesLoading(false));
    return () => ctrl.abort();
  }, [user]);

  /* Rule 3: fetch trades in the event handler, not an effect */
  const switchInfoTab = useCallback((tab: InfoTab) => {
    setInfoTab(tab);
    if (tab === 'trades') fetchTradesData();
  }, [fetchTradesData]);

  const [confirmOpen, setConfirmOpen] = useState(false);
  const CONFIRM_ORDER_KEY = 'perennia:skip_order_confirm';

  const doSubmit = useCallback(() => {
    if (!legs.length || !(qty > 0)) return;
    onSubmit({
      legs,
      orderType,
      duration,
      limitPrice: limitPrice !== '' ? parseFloat(limitPrice) : undefined,
      stopPrice: stopPrice !== '' ? parseFloat(stopPrice) : undefined,
      qty,
    });
  }, [legs, qty, onSubmit, orderType, duration, limitPrice, stopPrice]);

  const handleSend = () => {
    if (!legs.length) return;
    if (shouldSkipConfirm(CONFIRM_ORDER_KEY)) {
      doSubmit();
    } else {
      setConfirmOpen(true);
    }
  };

  const legDesc = primaryLeg
    ? `${primaryLeg.optionType === 'call' ? 'Call' : 'Put'} $${primaryLeg.strike.toLocaleString()}`
    : 'Select from chain';

  /* ── Payoff curve ── */
  const payoffData = useMemo(() => {
    if (!legs.length) return [];
    const amt = qty || 0.1;
    const points: { spot: number; pnl: number; positive: number; negative: number }[] = [];
    const minStrike = Math.min(...legs.map(l => l.strike));
    const maxStrike = Math.max(...legs.map(l => l.strike));
    const low = Math.max(0, Math.min(spot * 0.65, minStrike * 0.85));
    const high = Math.max(spot * 1.35, maxStrike * 1.15);
    const steps = 100;
    for (let i = 0; i <= steps; i++) {
      const s = low + ((high - low) * i) / steps;
      let pnl = 0;
      for (const leg of legs) {
        const isCall = leg.optionType === 'call';
        const isLong = leg.action.startsWith('Buy');
        const intrinsic = isCall ? Math.max(0, s - leg.strike) : Math.max(0, leg.strike - s);
        const legPnl = (intrinsic - leg.limitPrice) * leg.qty * amt;
        pnl += isLong ? legPnl : -legPnl;
      }
      pnl = Math.round(pnl * 100) / 100;
      points.push({
        spot: Math.round(s * 100) / 100,
        pnl,
        positive: Math.max(0, pnl),
        negative: Math.min(0, pnl),
      });
    }
    return points;
  }, [legs, spot, qty]);

  const payoffScale = useMemo(() => {
    if (!strategyAnalysis || !strategyBaseSize || strategyBaseSize <= 0) return 1;
    return (qty || 0.1) / strategyBaseSize;
  }, [qty, strategyAnalysis, strategyBaseSize]);

  const displayedPayoffData = useMemo(() => {
    if (!strategyAnalysis?.payoff_curve?.length) {
      return payoffData;
    }
    return strategyAnalysis.payoff_curve.map(point => {
      const pnl = Math.round(point.pnl * payoffScale * 100) / 100;
      return {
        spot: point.spot,
        pnl,
        positive: Math.max(0, pnl),
        negative: Math.min(0, pnl),
      };
    });
  }, [payoffData, payoffScale, strategyAnalysis]);

  const payoffMaxLoss = displayedPayoffData.length ? Math.min(...displayedPayoffData.map(d => d.pnl)) : 0;
  const payoffMaxProfit = displayedPayoffData.length ? Math.max(...displayedPayoffData.map(d => d.pnl)) : 0;
  const breakevens = useMemo(() => {
    if (strategyAnalysis?.breakevens?.length) {
      return strategyAnalysis.breakevens;
    }
    if (!displayedPayoffData.length) return [] as number[];
    const out: number[] = [];
    for (let i = 1; i < displayedPayoffData.length; i++) {
      const a = displayedPayoffData[i - 1];
      const b = displayedPayoffData[i];
      if (a.pnl === 0) {
        out.push(a.spot);
        continue;
      }
      const crossed = (a.pnl < 0 && b.pnl > 0) || (a.pnl > 0 && b.pnl < 0) || b.pnl === 0;
      if (!crossed) continue;
      const denom = Math.abs(a.pnl) + Math.abs(b.pnl);
      const t = denom > 0 ? Math.abs(a.pnl) / denom : 0;
      out.push(a.spot + (b.spot - a.spot) * t);
    }
    const deduped: number[] = [];
    for (const be of out) {
      if (!deduped.some(x => Math.abs(x - be) < 1)) deduped.push(be);
    }
    return deduped;
  }, [displayedPayoffData, strategyAnalysis]);

  const inputSt: React.CSSProperties = {
    background: BG, border: `1px solid ${BORDER}`, color: WHITE,
    fontFamily: MONO, fontSize: 12, outline: 'none', padding: '5px 8px', width: '100%',
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', background: BG, overflow: 'hidden' }}>

      {/* Balance + Deposit/Withdraw */}
      {walletConnected && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 8,
          padding: '8px 12px', borderBottom: `1px solid ${LINE}`, flexShrink: 0,
          background: PANEL,
        }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            {agentWalletAddress && (
              <AgentWalletLabel address={agentWalletAddress} dim={DIM} gray={GRAY} accent={ACCENT} mono={MONO} />
            )}
            <div style={{ fontSize: 9, color: DIM, letterSpacing: '0.06em', marginBottom: 2 }}>BALANCE</div>
            <div style={{ fontSize: 13, fontWeight: 700, color: WHITE }}>
              {balance != null ? fmtPrice(balance) : '—'}
              <span style={{ fontSize: 9, color: DIM, fontWeight: 400, marginLeft: 4 }}>USDP</span>
            </div>
          </div>
          <button
            onClick={onDeposit}
            style={{
              fontFamily: MONO, fontSize: 10, fontWeight: 700, letterSpacing: '0.05em',
              padding: '6px 14px', cursor: 'pointer', borderRadius: 3,
              background: 'rgba(0,229,255,0.1)', color: ACCENT,
              border: '1px solid rgba(0,229,255,0.3)', transition: 'all 0.12s',
            }}
            onMouseEnter={e => { const el = e.currentTarget as HTMLElement; el.style.background = 'rgba(0,229,255,0.18)'; el.style.borderColor = 'rgba(0,229,255,0.5)'; }}
            onMouseLeave={e => { const el = e.currentTarget as HTMLElement; el.style.background = 'rgba(0,229,255,0.1)'; el.style.borderColor = 'rgba(0,229,255,0.3)'; }}
          >
            Deposit
          </button>
          <button
            onClick={onWithdraw}
            style={{
              fontFamily: MONO, fontSize: 10, fontWeight: 700, letterSpacing: '0.05em',
              padding: '6px 14px', cursor: 'pointer', borderRadius: 3,
              background: 'transparent', color: GRAY,
              border: `1px solid ${BORDER}`, transition: 'all 0.12s',
            }}
            onMouseEnter={e => { const el = e.currentTarget as HTMLElement; el.style.borderColor = ACCENT; el.style.color = ACCENT; }}
            onMouseLeave={e => { const el = e.currentTarget as HTMLElement; el.style.borderColor = BORDER; el.style.color = GRAY; }}
          >
            Withdraw
          </button>
        </div>
      )}

      {/* Instrument label */}
      {primaryLeg && (
        <div style={{
          padding: '5px 12px', background: PANEL, borderBottom: `1px solid ${BORDER}`, flexShrink: 0,
          fontFamily: MONO, fontSize: 10, color: GRAY,
        }}>
          {primaryLeg.symbol.split(' ')[0]}{' '}
          <span style={{ color: WHITE, fontWeight: 600 }}>${primaryLeg.strike.toLocaleString()}</span>{' '}
          <span style={{ color: primaryLeg.optionType === 'call' ? GREEN : RED }}>
            {primaryLeg.optionType === 'call' ? 'Call' : 'Put'}
          </span> Perp
        </div>
      )}

      {/* Buy/Sell toggle */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', flexShrink: 0 }}>
        {(['buy', 'sell'] as const).map(s => {
          const active = (s === 'buy') === isBuy;
          const col = s === 'buy' ? GREEN : RED;
          return (
            <button key={s} onClick={() => setSide(s)} style={{
              fontFamily: MONO, fontSize: 11, fontWeight: 700, padding: '7px 0',
              cursor: 'pointer', border: 'none', letterSpacing: '0.06em',
              background: active ? (s === 'buy' ? 'rgba(0,212,146,0.12)' : 'rgba(255,80,104,0.10)') : SURFACE,
              color: active ? col : GRAY,
              borderBottom: active ? `2px solid ${col}` : `2px solid ${BORDER}`,
            }}>{s === 'buy' ? 'Buy to Open' : 'Sell to Open'}</button>
          );
        })}
      </div>

      {/* Scrollable form + tabs */}
      <div style={{ flex: 1, overflowY: 'auto' }}>
        <div style={{ padding: '8px 12px', display: 'flex', flexDirection: 'column', gap: 7 }}>

          {/* Legs */}
          {legs.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
              {legs.map(leg => {
                const isB = leg.action.startsWith('Buy');
                return (
                  <div key={leg.id} style={{
                    display: 'flex', alignItems: 'center', gap: 6,
                    padding: '5px 8px', background: SURFACE, border: `1px solid ${BORDER}`,
                  }}>
                    <span style={{ fontFamily: MONO, fontSize: 9, fontWeight: 700, padding: '1px 5px', color: isB ? GREEN : RED, background: isB ? GREEN_BG : RED_BG }}>{isB ? 'BUY' : 'SELL'}</span>
                    <span style={{ fontFamily: MONO, fontSize: 11, color: WHITE, flex: 1 }}>{leg.optionType === 'call' ? 'C' : 'P'} ${leg.strike.toLocaleString()}</span>
                    <span style={{ fontFamily: MONO, fontSize: 11, color: HIGHLIGHT }}>{fmtPrice(leg.limitPrice)}</span>
                    <button onClick={() => onRemoveLeg(leg.id)}
                      style={{ color: DIM, background: 'none', border: 'none', cursor: 'pointer', padding: '4px 6px', display: 'flex', alignItems: 'center', marginRight: -6 }}
                      onMouseEnter={e => (e.currentTarget.style.color = RED)}
                      onMouseLeave={e => (e.currentTarget.style.color = DIM)}
                    ><X size={13} /></button>
                  </div>
                );
              })}
            </div>
          )}

          {/* Order Type + Duration */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            <div>
              <div style={{ fontFamily: MONO, fontSize: 9, color: GRAY, letterSpacing: '0.08em', marginBottom: 2 }}>Order Type</div>
              <Select value={orderType} onChange={v => setOrderType(v as OrderType)} options={ORDER_TYPES} style={{ width: '100%' }} />
            </div>
            <div>
              <div style={{ fontFamily: MONO, fontSize: 9, color: GRAY, letterSpacing: '0.08em', marginBottom: 2 }}>Duration</div>
              <Select value={duration} onChange={v => setDuration(v as OrderDuration)} options={DURATIONS.map(d => ({ value: d, label: d }))} style={{ width: '100%' }} />
            </div>
          </div>

          {/* Limit Price */}
          {(orderType === 'limit' || orderType === 'stop_limit') && (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>Limit Price</span>
                {askPrice > 0 && <span style={{ fontFamily: MONO, fontSize: 10, color: DIM }}>Ask: {fmtPrice(askPrice)}</span>}
              </div>
              <div style={{ position: 'relative' }}>
                <span style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', fontFamily: MONO, fontSize: 13, color: DIM, pointerEvents: 'none' }}>$</span>
                <input type="number" min="0" step="0.01" placeholder={Math.abs(natural).toFixed(2) || '0.00'}
                  value={limitPrice} onChange={e => { const v = e.target.value; if (v === '' || parseFloat(v) >= 0) setLimitPrice(v); }} style={{ ...inputSt, paddingLeft: 22 }} />
              </div>
            </div>
          )}

          {(orderType === 'stop' || orderType === 'stop_limit') && (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>Stop Price</span>
                {askPrice > 0 && <span style={{ fontFamily: MONO, fontSize: 10, color: DIM }}>Mark: {fmtPrice(askPrice)}</span>}
              </div>
              <div style={{ position: 'relative' }}>
                <span style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', fontFamily: MONO, fontSize: 13, color: DIM, pointerEvents: 'none' }}>$</span>
                <input type="number" min="0" step="0.01" placeholder={Math.abs(natural).toFixed(2) || '0.00'}
                  value={stopPrice} onChange={e => { const v = e.target.value; if (v === '' || parseFloat(v) >= 0) setStopPrice(v); }} style={{ ...inputSt, paddingLeft: 22 }} />
              </div>
            </div>
          )}

          {/* Amount (in dollars) */}
          <div>
            <div style={{ fontFamily: MONO, fontSize: 9, color: GRAY, letterSpacing: '0.08em', marginBottom: 2 }}>Amount (USD)</div>
            <div style={{ position: 'relative' }}>
              <span style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', fontFamily: MONO, fontSize: 13, color: DIM, pointerEvents: 'none' }}>$</span>
              <input type="number" step="1" min="1" value={amount} placeholder="Enter amount"
                onChange={e => setAmount(e.target.value)} style={{ ...inputSt, paddingLeft: 22 }} />
            </div>

            {/* Percentage of balance */}
            {(() => {
              const bal = balance ?? 0;
              const hasBalance = bal > 0;

              return (
                <>
                  <div style={{ display: 'flex', gap: 4, marginTop: 4 }}>
                    {[10, 25, 50, 75, 100].map(pct => {
                      const pctDollar = Math.floor(bal * (pct / 100) * 100) / 100;
                      const enabled = hasBalance && pctDollar > 0;
                      const active = enabled && Math.abs(dollarAmount - pctDollar) < 0.01;
                      return (
                        <button
                          key={pct}
                          onClick={() => {
                            if (!legs.length) { toast.error('Select a contract from the chain first.'); return; }
                            if (!hasBalance) { toast.error('Deposit funds to your agent wallet first.'); return; }
                            setAmount(pctDollar.toFixed(2));
                          }}
                          title={enabled ? `$${pctDollar.toFixed(2)}` : undefined}
                          style={{
                            flex: 1, padding: '4px 0', cursor: enabled ? 'pointer' : 'not-allowed',
                            fontFamily: MONO, fontSize: 9, fontWeight: 600, letterSpacing: '0.04em',
                            background: active ? ACCENT : BG,
                            border: `1px solid ${active ? ACCENT : BORDER}`, borderRadius: 2,
                            color: active ? '#000' : enabled ? WHITE : DIM,
                            transition: 'all 0.12s',
                          }}
                          onMouseEnter={e => { if (enabled && !active) { e.currentTarget.style.borderColor = ACCENT; e.currentTarget.style.color = ACCENT; } }}
                          onMouseLeave={e => { if (!active) { e.currentTarget.style.borderColor = BORDER; e.currentTarget.style.color = enabled ? WHITE : DIM; } }}
                        >
                          {pct}%
                        </button>
                      );
                    })}
                  </div>
                  <input
                    type="range" min="1" max={hasBalance ? bal : 100} step="1"
                    value={Math.min(dollarAmount, hasBalance ? bal : 100)}
                    onChange={e => setAmount(e.target.value)}
                    style={{
                      width: '100%', marginTop: 4, height: 4, cursor: 'pointer',
                      accentColor: ACCENT, opacity: hasBalance ? 1 : 0.4,
                    }}
                  />
                  {hasBalance && (
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontFamily: MONO, fontSize: 8, color: DIM, marginTop: 1 }}>
                      <span>$1</span>
                      <span>Max: ${bal.toFixed(2)}</span>
                    </div>
                  )}
                  {dollarAmount > 0 && qty > 0 && (
                    <div style={{ fontFamily: MONO, fontSize: 9, color: exceedsPositionLimit ? RED : DIM, marginTop: 2, textAlign: 'right' }}>
                      ≈ {qty} contract{qty !== 1 ? 's' : ''}
                      {maxQtyPerOrder != null && ` / max ${maxQtyPerOrder}`}
                    </div>
                  )}
                </>
              );
            })()}
          </div>

          {/* Validation warnings */}
          {noGas && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,152,0,0.1)', border: `1px solid rgba(255,152,0,0.4)`,
              fontFamily: MONO, fontSize: 10, color: '#ff9800',
              display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8,
            }}>
              <span>Agent wallet needs SOL for gas fees.</span>
              <span
                onClick={() => onDeposit?.()}
                style={{ cursor: 'pointer', textDecoration: 'underline', color: '#ffb74d', whiteSpace: 'nowrap' }}
              >
                Deposit SOL
              </span>
            </div>
          )}
          {marginExceedsBalance && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,23,68,0.1)', border: `1px solid rgba(255,23,68,0.3)`,
              fontFamily: MONO, fontSize: 10, color: RED,
            }}>
              Insufficient balance — margin required ({fmtPrice(totalMargin!)}) exceeds deposited funds ({fmtPrice(balance!)}).
            </div>
          )}
          {exceedsPositionLimit && maxQtyPerOrder != null && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,23,68,0.1)', border: `1px solid rgba(255,23,68,0.3)`,
              fontFamily: MONO, fontSize: 10, color: RED,
            }}>
              Position size {qty} exceeds per-position limit of {maxQtyPerOrder} contracts. Reduce the amount.
            </div>
          )}
          {missingLimitPrice && legs.length > 0 && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,152,0,0.08)', border: `1px solid rgba(255,152,0,0.3)`,
              fontFamily: MONO, fontSize: 10, color: '#ff9800',
            }}>
              Limit price is required for {orderType} orders.
            </div>
          )}
          {missingStopPrice && legs.length > 0 && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,152,0,0.08)', border: `1px solid rgba(255,152,0,0.3)`,
              fontFamily: MONO, fontSize: 10, color: '#ff9800',
            }}>
              Stop price is required for {orderType} orders.
            </div>
          )}
          {precheckFailed && precheck?.reason && (
            <div style={{
              padding: '5px 8px', marginBottom: 4, borderRadius: 3,
              background: 'rgba(255,23,68,0.1)', border: `1px solid rgba(255,23,68,0.3)`,
              fontFamily: MONO, fontSize: 10, color: RED,
            }}>
              {legs.length > 1 ? 'Cannot place strategy: ' : 'Cannot place order: '}{precheck.reason}
            </div>
          )}
          {precheckPending && !precheckFailed && legs.length >= 1 && (
            <div style={{
              padding: '4px 8px', marginBottom: 4,
              fontFamily: MONO, fontSize: 9, color: DIM, letterSpacing: '0.04em',
            }}>
              Checking margin &amp; hedge liquidity…
            </div>
          )}

          {/* Place Order */}
          <button onClick={handleSend} disabled={orderBlocked}
            style={{
              fontFamily: MONO, fontSize: 11, fontWeight: 700, letterSpacing: '0.06em',
              padding: '8px 0', cursor: orderBlocked ? 'not-allowed' : 'pointer', width: '100%',
              background: orderBlocked ? SURFACE : isBuy ? GREEN_DIM : 'rgba(58,16,24,0.9)',
              color: orderBlocked ? DIM : isBuy ? GREEN : RED,
              border: `1px solid ${orderBlocked ? BORDER : isBuy ? 'rgba(0,212,146,0.4)' : 'rgba(255,80,104,0.4)'}`,
              opacity: orderBlocked ? 0.6 : 1,
              transition: 'background 0.12s',
            }}
            onMouseEnter={e => { if (!orderBlocked) (e.currentTarget as HTMLElement).style.background = isBuy ? 'rgba(10,51,37,0.95)' : 'rgba(58,16,24,1)'; }}
            onMouseLeave={e => { if (!orderBlocked) (e.currentTarget as HTMLElement).style.background = isBuy ? GREEN_DIM : 'rgba(58,16,24,0.9)'; }}
          >
            {noGas ? 'No SOL for Gas' : noLegs ? 'Enter Amount' : legs.length ? `${isBuy ? 'Buy' : 'Sell'} ${legs.length > 1 ? `${legs.length}-Leg` : legDesc}` : 'Enter Amount'}
          </button>

          {/* Cost breakdown */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 1, fontFamily: MONO, fontSize: 10 }}>
            {[
              {
                label: isBuy ? 'Max Cost' : 'Min Received',
                val: legs.length ? fmtPrice(maxCost) : '$0.00',
                color: WHITE, bold: true,
              },
              {
                label: 'Margin Required',
                val: totalMargin != null ? fmtPrice(totalMargin) : '--',
                color: marginExceedsBalance ? RED : totalMargin != null ? HIGHLIGHT : GRAY,
              },
              {
                label: 'Est. Fee',
                val: totalFee != null ? fmtPrice(totalFee) : '--',
                color: totalFee != null ? DIM : DIM,
              },
            ].map(({ label, val, color, bold }) => (
              <div key={label} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
                <span style={{ color: GRAY }}>{label}</span>
                <span style={{ color, fontWeight: bold ? 700 : 400 }}>{val}</span>
              </div>
            ))}
          </div>

          {orderNotice && (
            <div style={{
              padding: '6px 8px',
              border: `1px solid rgba(0,229,255,0.18)`,
              background: 'rgba(0,229,255,0.06)',
              color: WHITE,
              fontFamily: MONO,
              fontSize: 10,
            }}>
              {orderNotice}
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <div style={{ fontFamily: MONO, fontSize: 9, color: GRAY, letterSpacing: '0.08em' }}>
              Active Orders
            </div>
            {orders.length === 0 ? (
              <div style={{ fontFamily: MONO, fontSize: 10, color: DIM, padding: '8px 0' }}>
                No resting orders
              </div>
            ) : orders.map((order) => (
              <div key={order.id} style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                padding: '6px 8px',
                background: SURFACE,
                border: `1px solid ${BORDER}`,
                fontFamily: MONO,
                fontSize: 10,
              }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ color: WHITE, fontWeight: 700 }}>
                    {order.asset} {order.option_type === 'call' ? 'C' : 'P'}{order.strike.toLocaleString()} {order.is_long ? 'BUY' : 'SELL'}
                  </div>
                  <div style={{ color: GRAY }}>
                    {order.order_type.toUpperCase()} {order.duration} · {order.remaining_size.toFixed(2)} left
                  </div>
                </div>
                <div style={{ color: HIGHLIGHT, textAlign: 'right' }}>
                  {order.limit_price != null ? fmtPrice(order.limit_price) : order.stop_price != null ? `Stop ${fmtPrice(order.stop_price)}` : 'MKT'}
                </div>
                <button onClick={() => onCancelOrder(order.id)} style={{
                  fontFamily: MONO,
                  fontSize: 9,
                  padding: '3px 6px',
                  cursor: 'pointer',
                  background: 'transparent',
                  border: `1px solid rgba(255,23,68,0.35)`,
                  color: RED,
                }}>
                  CANCEL
                </button>
              </div>
            ))}
          </div>
        </div>

          {/* ═══ Payoff | Greeks | Trades tabs ═══ */}
          <div style={{ borderTop: `1px solid ${BORDER}` }}>
            <div style={{ display: 'flex', background: PANEL }}>
            {(['payoff', 'greeks', 'trades'] as InfoTab[]).map(t => (
              <button key={t} onClick={() => switchInfoTab(t)} style={{
                flex: 1, padding: '5px 0', fontFamily: MONO, fontSize: 10,
                color: infoTab === t ? WHITE : GRAY, cursor: 'pointer',
                background: 'transparent', border: 'none', textTransform: 'capitalize',
                borderBottom: infoTab === t ? `2px solid ${ACCENT}` : '2px solid transparent',
                fontWeight: infoTab === t ? 600 : 400,
              }}>{t.charAt(0).toUpperCase() + t.slice(1)}</button>
            ))}
          </div>

          {/* ── PAYOFF TAB ── */}
          {infoTab === 'payoff' && (
            <div style={{ padding: '6px 10px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontFamily: MONO, fontSize: 10, marginBottom: 8 }}>
                <div>
                  <div style={{ color: GRAY, marginBottom: 2 }}>Max Loss</div>
                  <div style={{ color: RED, fontWeight: 700, fontSize: 11 }}>
                    {displayedPayoffData.length ? (payoffMaxLoss <= -9999 ? 'Infinity' : fmtPrice(Math.abs(payoffMaxLoss))) : '$0.00'}
                  </div>
                </div>
                <div style={{ textAlign: 'center' }}>
                  <div style={{ color: GRAY, marginBottom: 2 }}>Break Even</div>
                  <div style={{ color: WHITE, fontWeight: 700, fontSize: 11 }}>
                    {breakevens.length ? breakevens.map(v => `$${Math.round(v).toLocaleString()}`).join(' / ') : '--'}
                  </div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div style={{ color: GRAY, marginBottom: 2 }}>Max Profit</div>
                  <div style={{ color: GREEN, fontWeight: 700, fontSize: 11 }}>
                    {displayedPayoffData.length ? (payoffMaxProfit >= 9999 ? 'Infinity' : fmtPrice(payoffMaxProfit)) : '$0.00'}
                  </div>
                </div>
              </div>

              {displayedPayoffData.length > 0 ? (
                <div style={{ fontFamily: MONO }}>
                  <div style={{ textAlign: 'center', fontFamily: MONO, fontSize: 10, color: WHITE, marginBottom: 4 }}>
                    {primaryLeg?.symbol.split(' ')[0] ?? 'BTC'} ${spot.toLocaleString()}
                  </div>
                  <div style={{ width: '100%', height: 140, display: 'flex', justifyContent: 'center' }}>
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={displayedPayoffData} margin={{ top: 4, right: 18, bottom: 4, left: 18 }}>
                      <defs>
                        <linearGradient id="profitFill" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0%" stopColor={GREEN} stopOpacity={0.3} />
                          <stop offset="100%" stopColor={GREEN} stopOpacity={0.02} />
                        </linearGradient>
                        <linearGradient id="lossFill" x1="0" y1="1" x2="0" y2="0">
                          <stop offset="0%" stopColor={RED} stopOpacity={0.3} />
                          <stop offset="100%" stopColor={RED} stopOpacity={0.02} />
                        </linearGradient>
                      </defs>
                      <XAxis dataKey="spot" type="number" domain={['dataMin', 'dataMax']}
                        tickFormatter={(v: number) => '$' + (v / 1000).toFixed(0) + 'k'}
                        stroke="#2a2e38" tick={{ fontSize: 9, fill: GRAY, fontFamily: MONO }} />
                      <YAxis width={42} tickFormatter={(v: number) => '$' + v.toFixed(0)}
                        stroke="#2a2e38" tick={{ fontSize: 9, fill: GRAY, fontFamily: MONO }} />
                      <Tooltip contentStyle={{ backgroundColor: '#12151c', border: `1px solid #2a2e38`, borderRadius: 0, fontSize: 10, fontFamily: MONO }}
                        labelStyle={{ color: GRAY }} labelFormatter={(v: number) => 'Spot: $' + v.toLocaleString()}
                        formatter={(v: number) => ['$' + v.toFixed(2), 'P&L']} />
                      <ReferenceLine y={0} stroke="#2a2e38" strokeDasharray="3 3" />
                      <ReferenceLine x={spot} stroke="rgba(0,229,255,0.4)" strokeDasharray="4 4" />
                      <Area type="monotone" dataKey="positive" stroke={GREEN} strokeWidth={1.5} fill="url(#profitFill)" />
                      <Area type="monotone" dataKey="negative" stroke={RED} strokeWidth={1.5} fill="url(#lossFill)" />
                      <Line type="monotone" dataKey="pnl" stroke={GREEN} strokeWidth={0} dot={false} />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              ) : (
                <div style={{ fontFamily: MONO, fontSize: 10, color: DIM, textAlign: 'center', padding: '30px 0' }}>
                  Add legs to see payoff
                </div>
              )}
            </div>
          )}

          {/* ── GREEKS TAB ── */}
          {infoTab === 'greeks' && (
            <div style={{ padding: '6px 10px', display: 'flex', flexDirection: 'column', gap: 5 }}>
              {[
                { label: 'Net Delta', val: `${greeks.net_delta >= 0 ? '+' : ''}${fmtGreek(greeks.net_delta)}`, sub: 'BTC', color: greeks.net_delta >= 0 ? GREEN : RED },
                { label: 'Net Gamma', val: fmtGreek(greeks.net_gamma, 6), sub: '', color: CYAN },
                { label: 'Net Theta', val: fmtPrice(greeks.net_theta), sub: '/hr', color: greeks.net_theta >= 0 ? GREEN : HIGHLIGHT },
                { label: 'Net Vega', val: fmtGreek(greeks.net_vega), sub: '', color: PURPLE },
              ].map(({ label, val, sub, color }) => (
                <div key={label} style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  padding: '4px 8px', background: SURFACE, border: `1px solid ${BORDER}`, fontFamily: MONO,
                }}>
                  <span style={{ fontSize: 11, color: GRAY }}>{label}</span>
                  <span>
                    <span style={{ fontSize: 12, fontWeight: 700, color }}>{val}</span>
                    {sub && <span style={{ fontSize: 10, color: DIM, marginLeft: 3 }}>{sub}</span>}
                  </span>
                </div>
              ))}

              <div style={{
                display: 'flex', alignItems: 'center', gap: 8,
                padding: '4px 8px', background: SURFACE, border: `1px solid ${BORDER}`, fontFamily: MONO,
              }}>
                <div style={{ width: 6, height: 6, borderRadius: '50%', background: hedge.is_balanced ? GREEN : HIGHLIGHT }} />
                <span style={{ fontSize: 11, color: hedge.is_balanced ? GREEN : HIGHLIGHT }}>
                  Hedge {hedge.is_balanced ? 'Balanced' : 'Rebalancing'}
                </span>
                {Math.abs(hedge.deficit) > 0.0001 && (
                  <span style={{ fontSize: 10, color: DIM, marginLeft: 'auto' }}>{fmtGreek(hedge.deficit)}</span>
                )}
              </div>

              <div style={{
                display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                padding: '4px 8px', background: SURFACE, border: `1px solid ${BORDER}`, fontFamily: MONO,
              }}>
                <span style={{ fontSize: 11, color: GRAY }}>Funding</span>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <div style={{ width: 40, height: 3, background: 'rgba(138,151,178,0.15)' }}>
                    <div style={{ height: '100%', width: `${Math.round(fundingPct)}%`, background: ACCENT }} />
                  </div>
                  <span style={{ fontSize: 12, fontWeight: 700, color: HIGHLIGHT }}>{fmtCountdown(fundingCountdown)}</span>
                </div>
              </div>
            </div>
          )}

          {/* ── TRADES TAB ── */}
          {infoTab === 'trades' && (
            <div style={{ fontFamily: MONO }}>
              {!user ? (
                <div style={{ fontSize: 10, color: DIM, textAlign: 'center', padding: '24px 0' }}>
                  Connect wallet to view trade history
                </div>
              ) : tradesLoading ? (
                <div style={{ fontSize: 10, color: DIM, textAlign: 'center', padding: '24px 0' }}>
                  Loading…
                </div>
              ) : trades.length === 0 ? (
                <div style={{ fontSize: 10, color: DIM, textAlign: 'center', padding: '24px 0' }}>
                  No closed trades yet
                </div>
              ) : (
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 10 }}>
                    <thead>
                      <tr style={{ background: SURFACE }}>
                        {['SYMBOL', 'SIDE', 'SIZE', 'ENTRY', 'P&L', 'CLOSED'].map(h => (
                          <th key={h} style={{
                            padding: '4px 6px', textAlign: h === 'SYMBOL' ? 'left' : 'right',
                            color: GRAY, letterSpacing: '0.05em', fontWeight: 700, fontSize: 9,
                            borderBottom: `1px solid ${BORDER}`,
                          }}>{h}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {trades.map((t, i) => {
                        const pnlColor = t.realized_pnl >= 0 ? GREEN : RED;
                        return (
                          <tr key={t.id} style={{ background: i % 2 === 0 ? BG : SURFACE, borderBottom: `1px solid ${BORDER}` }}>
                            <td style={{ padding: '3px 6px', color: ACCENT, fontWeight: 700, whiteSpace: 'nowrap' }}>
                              {t.asset} {t.option_type === 'call' ? 'C' : 'P'}{t.strike.toLocaleString()}
                            </td>
                            <td style={{ padding: '3px 6px', textAlign: 'right' }}>
                              <span style={{
                                fontSize: 9, fontWeight: 700, padding: '1px 4px',
                                color: t.is_long ? GREEN : RED,
                                background: t.is_long ? 'rgba(24,199,134,0.1)' : 'rgba(255,99,120,0.1)',
                              }}>{t.is_long ? 'L' : 'S'}</span>
                            </td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: WHITE }}>{t.size.toFixed(2)}</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: GRAY }}>{fmtPrice(t.entry_mark)}</td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: pnlColor, fontWeight: 700 }}>
                              {t.realized_pnl >= 0 ? '+' : ''}{fmtPrice(t.realized_pnl)}
                            </td>
                            <td style={{ padding: '3px 6px', textAlign: 'right', color: DIM, fontSize: 9, whiteSpace: 'nowrap' }}>
                              {fmtTs(t.closed_at)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}

        </div>
      </div>
      {/* Order confirmation dialog */}
      <ConfirmDialog
        open={confirmOpen}
        title="Confirm Order"
        storageKey={CONFIRM_ORDER_KEY}
        rows={[
          { label: 'Side', value: isBuy ? 'Buy' : 'Sell', color: isBuy ? GREEN : RED },
          { label: 'Size', value: `${parseFloat(amount) || 0.1} ${primaryLeg ? primaryLeg.symbol : 'BTC'}`, color: GREEN },
          { label: 'Price', value: orderType === 'market' ? 'Market' : limitPrice !== '' ? `$${parseFloat(limitPrice).toLocaleString()}` : '--' },
        ]}
        onConfirm={() => { setConfirmOpen(false); doSubmit(); }}
        onCancel={() => setConfirmOpen(false)}
      />
    </div>
  );
});

export default OrderPanel;
