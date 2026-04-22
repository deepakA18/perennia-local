import React, { useMemo, useCallback, useRef, useEffect } from 'react';
import type { OptionQuote, Position } from '../lib/types';
import { fmtPct, fmtGreek } from '../lib/format';
import type { OrderLeg } from './OrderPanel';
import { useTheme } from '../ThemeContext';
import Select from './Select';

interface Props {
  quotes: OptionQuote[];
  spot: number;
  strikes: number[];
  spread: SpreadType;
  strikeCount: ChainStrikeCount;
  period: ChainPeriod;
  asset: string;
  positions: Position[];
  loading?: boolean;
  onSpreadChange: (next: SpreadType) => void;
  onStrikeCountChange: (next: ChainStrikeCount) => void;
  onPeriodChange: (next: ChainPeriod) => void;
  onAssetChange: (next: string) => void;
  onAddLeg: (leg: Omit<OrderLeg, 'id'>) => void;
}

const SUPPORTED_ASSETS = ['BTC', 'ETH', 'SOL', 'HYPE', 'BNB', 'AVAX'];

const SPREAD_TYPES  = ['Single', 'Vertical', 'Straddle', 'Strangle', 'Butterfly', 'Condor'] as const;
export type SpreadType = (typeof SPREAD_TYPES)[number];
export type ChainStrikeCount = number | 'All';
export type ChainPeriod = 'EV' | '1D' | '7D' | '30D';

const STRIKE_COUNTS: ChainStrikeCount[] = [10, 15, 20, 30, 40, 'All'];
const PERIODS = [
  { label: 'Everlasting', tag: 'EV' as ChainPeriod },
  { label: '1-Day',       tag: '1D' as ChainPeriod },
  { label: '7-Day',       tag: '7D' as ChainPeriod },
  { label: '30-Day',      tag: '30D' as ChainPeriod },
];

function numFmt(v: number): string {
  if (!isFinite(v) || isNaN(v)) return '--';
  if (v === 0) return '0.00';
  if (Math.abs(v) >= 10000) return v.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (Math.abs(v) >= 100)   return v.toFixed(1);
  if (Math.abs(v) >= 1)     return v.toFixed(2);
  return v.toFixed(4);
}

function compactNum(v?: number | null): string {
  if (v == null || !Number.isFinite(v)) return '--';
  const abs = Math.abs(v);
  if (abs >= 1_000_000_000) return `${(v / 1_000_000_000).toFixed(1)}B`;
  if (abs >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (abs >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  if (abs >= 100) return v.toFixed(0);
  if (abs >= 10) return v.toFixed(1);
  return v.toFixed(2);
}

const SIDE_HEADERS = [
  { label: 'Bid Size' }, { label: 'Bid IV' }, { label: 'Bid' }, { label: 'Mark' },
  { label: 'Ask' }, { label: 'Ask IV' }, { label: 'Ask Size' }, { label: 'Delta' },
  { label: 'Mark IV' }, { label: 'Position' }, { label: 'Vol' }, { label: 'OI' },
] as const;

/* thStyle, selStyle, cell — moved inside component to access theme */

/**
 * useFlash — compute flash direction synchronously during render.
 * Returns [flashClass, flashColor, bumpKey].
 * bumpKey changes on every value change → use as React key to restart CSS animation instantly.
 */
function useFlash(value: number | undefined | null): [string, 'up' | 'down' | null, number] {
  const prevRef = useRef<number | null>(null);
  const dirRef = useRef<'up' | 'down' | null>(null);
  const keyRef = useRef(0);

  const cur = value ?? null;
  const prev = prevRef.current;

  if (prev !== null && cur !== null && cur !== prev) {
    dirRef.current = cur > prev ? 'up' : 'down';
    keyRef.current += 1;
  }
  prevRef.current = cur;

  const dir = dirRef.current;
  const cls = dir === 'up' ? 'flash-up' : dir === 'down' ? 'flash-down' : '';
  return [cls, dir, keyRef.current];
}

/* ── Stable formatters (module-level to avoid re-creation) ── */
const fmtGreek2 = (v: number) => fmtGreek(v, 2);

/* ── FlashCell: flashes green/red when a numeric value changes ── */
const FlashCell = React.memo(function FlashCell({ value, format, color, style, green, red, mono }: {
  value: number | undefined | null;
  format: (v: number) => string;
  color: string;
  style?: React.CSSProperties;
  green: string;
  red: string;
  mono: string;
}) {
  const [cls, dir, key] = useFlash(value);
  const display = value != null && Number.isFinite(value) ? format(value) : '--';
  const activeColor = dir ? (dir === 'up' ? green : red) : color;

  return (
    <td key={key} className={`price-cell ${cls}`} style={{ padding: '0 5px', fontSize: 13, fontFamily: mono, height: 28, ...style, color: activeColor }}>
      {display}
    </td>
  );
});

/* ── SpotPrice: flashes the toolbar spot price on tick ── */
function SpotPrice({ spot }: { spot: number }) {
  const { t: { GREEN, RED, WHITE, MONO } } = useTheme();
  const [cls, dir, key] = useFlash(spot);
  const color = dir ? (dir === 'up' ? GREEN : RED) : WHITE;

  return (
    <span key={key} className={`price-cell ${cls}`} style={{
      fontFamily: MONO, fontSize: 15, fontWeight: 700, color,
      padding: '0 2px', borderRadius: 2,
    }}>
      {spot > 0 ? spot.toLocaleString('en-US', { maximumFractionDigits: 0 }) : '—'}
    </span>
  );
}

/* ── FlashButton: bid/ask button with flash ── */
const FlashButton = React.memo(function FlashButton({ value, format, baseColor, dimColor, hoverColor, onClick, align, green, red, mono }: {
  value: number | undefined | null;
  format: (v: number) => string;
  baseColor: string;
  dimColor: string;
  hoverColor: string;
  onClick: () => void;
  align: 'left' | 'right';
  green: string;
  red: string;
  mono: string;
}) {
  const [cls, dir, key] = useFlash(value);
  const hasValue = value != null && Number.isFinite(value) && value !== 0;
  const display = hasValue ? format(value!) : '--';
  const activeColor = dir ? (dir === 'up' ? green : red) : (hasValue ? baseColor : dimColor);

  return (
    <button
      key={key}
      className={`price-cell ${cls}`}
      onClick={onClick}
      style={{
        fontFamily: mono, fontWeight: 700, fontSize: 13,
        color: activeColor,
        background: 'none', border: 'none',
        cursor: hasValue ? 'pointer' : 'default',
        padding: '1px 2px', textAlign: align,
      }}
      onMouseEnter={e => { if (hasValue) { (e.target as HTMLElement).style.color = hoverColor; (e.target as HTMLElement).style.textDecoration = 'underline'; }}}
      onMouseLeave={e => { (e.target as HTMLElement).style.color = hasValue ? baseColor : dimColor; (e.target as HTMLElement).style.textDecoration = 'none'; }}
    >
      {display}
    </button>
  );
});

const OptionChainPanel = React.memo(function OptionChainPanel({
  quotes,
  spot,
  strikes,
  spread,
  strikeCount,
  period,
  asset,
  positions,
  loading,
  onSpreadChange,
  onStrikeCountChange,
  onPeriodChange,
  onAssetChange,
  onAddLeg,
}: Props) {
  const { t: { BG, SURFACE, PANEL, BORDER, BORDER2, WHITE, GRAY, DIM, ACCENT, ACCENT_DIM, ACCENT_BG, GREEN, GREEN_DIM, GREEN_BG, RED, RED_DIM, RED_BG, HIGHLIGHT, CYAN, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const thStyle: React.CSSProperties = { padding: '3px 5px', fontFamily: MONO, fontSize: 10, color: GRAY, borderBottom: `1px solid ${BORDER}`, letterSpacing: '0.06em', whiteSpace: 'nowrap' };
  const cell = (extra: React.CSSProperties = {}): React.CSSProperties => ({ padding: '0 5px', fontSize: 13, fontFamily: MONO, height: 28, ...extra });
  const tableContainerRef = useRef<HTMLDivElement>(null);
  const callsScrollRef = useRef<HTMLDivElement>(null);
  const strikeScrollRef = useRef<HTMLDivElement>(null);
  const putsScrollRef = useRef<HTMLDivElement>(null);
  const isSyncing = useRef(false);
  const hasAutoScrolled = useRef(false);
  const prevAssetRef = useRef(asset);
  // Track session-open price for % change display (per asset) — use ref to avoid setState during render
  const sessionOpenRef = useRef<{ asset: string; price: number } | null>(null);
  if (spot > 0 && (sessionOpenRef.current === null || sessionOpenRef.current.asset !== asset)) {
    sessionOpenRef.current = { asset, price: spot };
  }
  const sessionOpen = sessionOpenRef.current;
  const spotChangePct = spot > 0 && sessionOpen && sessionOpen.asset === asset
    ? ((spot - sessionOpen.price) / sessionOpen.price) * 100
    : null;

  const calls = useMemo(() => {
    const m = new Map<number, OptionQuote>();
    for (const q of quotes) if (q.option_type === 'call') m.set(q.strike, q);
    return m;
  }, [quotes]);

  const puts = useMemo(() => {
    const m = new Map<number, OptionQuote>();
    for (const q of quotes) if (q.option_type === 'put') m.set(q.strike, q);
    return m;
  }, [quotes]);

  // Signed net size per (strike, optionType) for the current asset.
  // +N for long, -N for short. Multiple positions at the same strike sum.
  const positionMap = useMemo(() => {
    const m = new Map<string, number>();
    for (const p of positions) {
      if (p.asset !== asset) continue;
      const key = `${p.strike}:${p.option_type}`;
      const signed = (p.is_long ? 1 : -1) * p.size;
      m.set(key, (m.get(key) ?? 0) + signed);
    }
    return m;
  }, [positions, asset]);

  const atm = useMemo(() =>
    strikes.length > 0 ? strikes.reduce((c, k) => Math.abs(k - spot) < Math.abs(c - spot) ? k : c, strikes[0]) : 0,
    [strikes, spot]);

  const filteredStrikes = useMemo(() => {
    if (strikeCount === 'All') return strikes;
    if (strikes.length <= strikeCount) return strikes;
    const atmIdx = strikes.indexOf(atm);
    const half   = Math.floor(strikeCount / 2);
    const start  = Math.max(0, atmIdx - half);
    return strikes.slice(start, start + strikeCount);
  }, [strikes, strikeCount, atm]);

  // Auto-scroll to ATM row only on first load or when asset/strikeCount changes
  useEffect(() => {
    if (atm === 0 || filteredStrikes.length === 0) return;
    // Reset scroll flag when asset or strike count changes
    if (prevAssetRef.current !== asset) {
      hasAutoScrolled.current = false;
      prevAssetRef.current = asset;
    }
    if (hasAutoScrolled.current) return;
    hasAutoScrolled.current = true;
    requestAnimationFrame(() => {
      const row = strikeScrollRef.current?.querySelector(`[data-strike="${atm}"]`) as HTMLElement | null;
      if (row) row.scrollIntoView({ block: 'center', behavior: 'smooth' });
      if (callsScrollRef.current) {
        callsScrollRef.current.scrollLeft = callsScrollRef.current.scrollWidth;
      }
    });
  }, [atm, filteredStrikes, strikeCount, asset]);

  // Sync vertical + horizontal scroll across panels
  const syncScroll = useCallback((e: React.UIEvent<HTMLDivElement>) => {
    if (isSyncing.current) return;
    isSyncing.current = true;
    const { scrollTop, scrollLeft } = e.currentTarget;
    // Sync vertical scroll on all three panels
    for (const ref of [callsScrollRef, strikeScrollRef, putsScrollRef]) {
      if (ref.current && ref.current !== e.currentTarget) {
        ref.current.scrollTop = scrollTop;
      }
    }
    // Sync horizontal scroll between calls and puts only
    const src = e.currentTarget;
    if (src === callsScrollRef.current && putsScrollRef.current) {
      putsScrollRef.current.scrollLeft = scrollLeft;
    } else if (src === putsScrollRef.current && callsScrollRef.current) {
      callsScrollRef.current.scrollLeft = scrollLeft;
    }
    requestAnimationFrame(() => { isSyncing.current = false; });
  }, []);

  const orderedStrikes = useMemo(() => [...strikes].sort((a, b) => a - b), [strikes]);

  const getNeighborStrike = useCallback((K: number, delta: number): number | null => {
    const idx = orderedStrikes.indexOf(K);
    if (idx < 0) return null;
    const next = idx + delta;
    if (next < 0 || next >= orderedStrikes.length) return null;
    return orderedStrikes[next];
  }, [orderedStrikes]);

  const getQuoteAt = useCallback((K: number, optionType: 'call' | 'put'): OptionQuote | undefined => {
    return optionType === 'call' ? calls.get(K) : puts.get(K);
  }, [calls, puts]);

  const addSingleLeg = useCallback((
    K: number,
    optionType: 'call' | 'put',
    action: OrderLeg['action'],
    price: number,
    qty = 1,
    quote?: OptionQuote,
  ) => {
    onAddLeg({
      strike: K,
      optionType,
      action,
      qty,
      limitPrice: price,
      symbol: `${asset} ${K}${optionType === 'call' ? 'C' : 'P'}`,
      marginRequired: quote?.margin_required,
      // feePerUnit = price × taker_fee_rate (flat fee on notional value of premium)
      feePerUnit: quote?.taker_fee_rate != null ? price * quote.taker_fee_rate : undefined,
      bid: quote?.bid,
      ask: quote?.ask,
      mid: quote?.mid,
      iv: quote?.iv,
    });
  }, [onAddLeg, asset]);

  const appendLegBySide = useCallback((K: number, optionType: 'call' | 'put', isBuy: boolean, qty = 1) => {
    const quote = getQuoteAt(K, optionType);
    if (!quote) return false;
    addSingleLeg(
      K,
      optionType,
      isBuy ? 'Buy to Open' : 'Sell to Open',
      isBuy ? quote.ask : quote.bid,
      qty,
      quote,
    );
    return true;
  }, [addSingleLeg, getQuoteAt]);

  const addSpreadLegs = useCallback((
    K: number,
    optionType: 'call' | 'put',
    action: OrderLeg['action'],
    price: number,
    quote?: OptionQuote,
  ) => {
    const isBuy = action.startsWith('Buy');

    if (spread === 'Single') {
      addSingleLeg(K, optionType, action, price, 1, quote);
      return;
    }

    if (spread === 'Vertical') {
      const otmStep = optionType === 'call' ? 1 : -1;
      const hedgeStrike = getNeighborStrike(K, otmStep);
      addSingleLeg(K, optionType, action, price, 1, quote);
      if (hedgeStrike != null) {
        void appendLegBySide(hedgeStrike, optionType, !isBuy, 1);
      }
      return;
    }

    if (spread === 'Straddle') {
      addSingleLeg(K, optionType, action, price, 1, quote);
      const otherType: 'call' | 'put' = optionType === 'call' ? 'put' : 'call';
      void appendLegBySide(K, otherType, isBuy, 1);
      return;
    }

    if (spread === 'Strangle') {
      const lower = getNeighborStrike(K, -1);
      const upper = getNeighborStrike(K, 1);
      if (lower == null || upper == null) {
        addSingleLeg(K, optionType, action, price, 1);
        return;
      }
      const putStrike = optionType === 'put' ? K : lower;
      const callStrike = optionType === 'call' ? K : upper;
      void appendLegBySide(putStrike, 'put', isBuy, 1);
      void appendLegBySide(callStrike, 'call', isBuy, 1);
      return;
    }

    if (spread === 'Butterfly') {
      const lower = getNeighborStrike(K, -1);
      const upper = getNeighborStrike(K, 1);
      if (lower == null || upper == null) {
        addSingleLeg(K, optionType, action, price, 1);
        return;
      }
      void appendLegBySide(lower, optionType, isBuy, 1);
      void appendLegBySide(K, optionType, !isBuy, 2);
      void appendLegBySide(upper, optionType, isBuy, 1);
      return;
    }

    if (spread === 'Condor') {
      const wingLow = getNeighborStrike(K, -2);
      const bodyLow = getNeighborStrike(K, -1);
      const bodyHigh = getNeighborStrike(K, 1);
      const wingHigh = getNeighborStrike(K, 2);
      if (wingLow == null || bodyLow == null || bodyHigh == null || wingHigh == null) {
        addSingleLeg(K, optionType, action, price, 1);
        return;
      }

      // Iron condor template:
      // short body on both sides, long wings for protection (reversed for long condor).
      const bodyBuy = isBuy;
      const wingBuy = !isBuy;

      void appendLegBySide(wingLow, 'put', wingBuy, 1);
      void appendLegBySide(bodyLow, 'put', bodyBuy, 1);
      void appendLegBySide(bodyHigh, 'call', bodyBuy, 1);
      void appendLegBySide(wingHigh, 'call', wingBuy, 1);
      return;
    }

    addSingleLeg(K, optionType, action, price, 1, quote);
  }, [addSingleLeg, appendLegBySide, getNeighborStrike, spread]);

  return (
    <div className="flex flex-col flex-1 overflow-hidden" style={{ background: BG }}>

      {/* ── Toolbar ── */}
      <div style={{ overflowX: 'auto', flexShrink: 0, borderBottom: `1px solid ${BORDER}` }}>
        <div style={{
          display: 'flex', alignItems: 'center', height: 30,
          background: SURFACE, padding: '0 10px', gap: 10, minWidth: 480, whiteSpace: 'nowrap',
        }}>
          <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>PAIR</span>
          <Select value={asset} onChange={onAssetChange} options={SUPPORTED_ASSETS.map(a => ({ value: a, label: `${a}/USD` }))} />

          <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>SPREAD</span>
          <Select value={spread} onChange={v => onSpreadChange(v as SpreadType)} options={SPREAD_TYPES.map(t => ({ value: t, label: t }))} />

          <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>STRIKES</span>
          <Select
            value={String(strikeCount)}
            onChange={v => onStrikeCountChange(v === 'All' ? 'All' : parseInt(v, 10))}
            options={STRIKE_COUNTS.map(c => ({ value: String(c), label: String(c) }))}
          />

          <div style={{ flex: 1 }} />

          <span style={{ fontFamily: MONO, fontSize: 10, color: GRAY }}>LAST</span>
          <SpotPrice spot={spot} />
          {spotChangePct !== null && (
            <span style={{ fontFamily: MONO, fontSize: 11, color: spotChangePct >= 0 ? GREEN : RED }}>
              {spotChangePct >= 0 ? '+' : ''}{spotChangePct.toFixed(2)}%
            </span>
          )}
        </div>
      </div>


      {/* ── Three-panel chain: Calls | Strike (fixed) | Puts ── */}
      <div ref={tableContainerRef} style={{ display: 'flex', flex: 1, minHeight: 0, overflow: 'hidden', position: 'relative' }}>
        {loading && (
          <div className="chain-loading-overlay">
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 10 }}>
              <div className="chain-spinner" />
              <span className="chain-loading-label">LOADING CHAIN…</span>
            </div>
          </div>
        )}

        {/* ─── CALLS panel (scroll horizontal, nearest-to-strike columns visible first) ─── */}
        <div ref={callsScrollRef} onScroll={syncScroll}
          style={{ flex: 1, overflow: 'auto', borderRight: `1px solid ${BORDER}` }}>
          <table className="border-collapse" style={{ fontFamily: MONO, fontSize: 13, minWidth: 680 }}>
            <thead className="sticky top-0 z-10">
              <tr style={{ height: 24 }}>
                <th colSpan={12} style={{
                  background: GREEN_BG, padding: '3px 6px', textAlign: 'center',
                  fontFamily: MONO, fontSize: 11, fontWeight: 700, letterSpacing: '0.25em',
                  color: GREEN, borderBottom: `1px solid ${GREEN}`,
                }}>◀ CALLS</th>
              </tr>
              <tr style={{ background: SURFACE, height: 22 }}>
                {SIDE_HEADERS.map(h => (
                  <th key={`c-${h.label}`} style={{ ...thStyle, textAlign: 'right', color: h.label === 'Bid' ? GREEN : h.label === 'Ask' ? RED : GRAY, fontWeight: (h.label === 'Bid' || h.label === 'Ask') ? 700 : 400, fontSize: (h.label === 'Bid' || h.label === 'Ask') ? 11 : 10 }}>{h.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filteredStrikes.map((K, idx) => {
                const c = calls.get(K);
                const isAtm = K === atm;
                const itmC = K < spot;
                const isH = false; /* hover via CSS */
                const cg = c?.greeks;
                const rowBg = isAtm ? ACCENT_BG : isH ? PANEL : idx % 2 === 0 ? BG : SURFACE;
                const dimC = (active: string) => itmC ? active : DIM;
                const posC = positionMap.get(`${K}:call`) ?? 0;
                return (
                  <React.Fragment key={K}>
                    <tr style={{ background: rowBg, borderBottom: `1px solid ${BORDER}`, height: 28 }}
                      className="chain-row">
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.bid_size} format={compactNum} color={dimC(GRAY)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.bid_iv} format={fmtPct} color={itmC ? GRAY : DIM} style={{ textAlign: 'right' }} />
                      <td style={{ padding: '0 8px', textAlign: 'right' }}>
                        <FlashButton green={GREEN} red={RED} mono={MONO} value={c?.bid} format={numFmt} baseColor={GREEN} dimColor={GREEN_DIM} hoverColor="#48e6a8" align="right"
                          onClick={() => c && addSpreadLegs(K, 'call', 'Sell to Open', c.bid, c)} />
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.mid} format={numFmt} color={dimC(WHITE)} style={{ textAlign: 'right' }} />
                      <td style={{ padding: '0 8px', textAlign: 'right' }}>
                        <FlashButton green={GREEN} red={RED} mono={MONO} value={c?.ask} format={numFmt} baseColor={RED} dimColor={RED_DIM} hoverColor="#ff8898" align="right"
                          onClick={() => c && addSpreadLegs(K, 'call', 'Buy to Open', c.ask, c)} />
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.ask_iv} format={fmtPct} color={itmC ? GRAY : DIM} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.ask_size} format={compactNum} color={dimC(GRAY)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={cg?.delta} format={fmtGreek2} color={dimC(CYAN)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.iv} format={fmtPct} color={dimC(GRAY)} style={{ textAlign: 'right' }} />
                      <td style={cell({ textAlign: 'right', color: posC > 0 ? GREEN : posC < 0 ? RED : DIM })}>
                        {posC === 0 ? '--' : (posC > 0 ? `+${numFmt(posC)}` : numFmt(posC))}
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.volume_24h} format={compactNum} color={DIM} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={c?.open_interest} format={compactNum} color={DIM} style={{ textAlign: 'right' }} />
                    </tr>
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
          {filteredStrikes.length === 0 && (
            <div style={{ height: 140, display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: MONO, fontSize: 13, color: DIM }}>—</div>
          )}
        </div>

        {/* ─── STRIKE panel (fixed, no horizontal scroll) ─── */}
        <div ref={strikeScrollRef} onScroll={syncScroll} className="strike-panel"
          style={{ flexShrink: 0, overflowY: 'auto', overflowX: 'hidden',
                   borderLeft: `1px solid ${BORDER}`, borderRight: `1px solid ${BORDER}` }}>
          <table className="border-collapse" style={{ fontFamily: MONO, fontSize: 13 }}>
            <thead className="sticky top-0 z-10">
              <tr style={{ height: 24 }}>
                <th style={{
                  background: PANEL, fontFamily: MONO, fontSize: 11, letterSpacing: '0.15em',
                  color: ACCENT, padding: '3px 12px', textAlign: 'center', borderBottom: `1px solid ${BORDER}`,
                  whiteSpace: 'nowrap',
                }}>STRIKE</th>
              </tr>
              <tr style={{ background: SURFACE, height: 22 }}>
                <th style={{ ...thStyle, textAlign: 'center', color: ACCENT, fontSize: 9 }}>Strike &#x25BE;</th>
              </tr>
            </thead>
            <tbody>
              {filteredStrikes.map((K, idx) => {
                const isAtm = K === atm;
                const isH = false; /* hover via CSS */
                const rowBg = isAtm ? ACCENT_BG : isH ? PANEL : idx % 2 === 0 ? BG : SURFACE;
                // Show spot price row right after ATM strike
                return (
                  <React.Fragment key={K}>
                    <tr data-strike={K}
                      style={{ background: rowBg, borderBottom: `1px solid ${BORDER}`, height: 28 }}
                      className="chain-row">
                      <td style={{
                        padding: '0 12px', textAlign: 'center', fontFamily: MONO, fontSize: 13,
                        fontWeight: isAtm ? 800 : 500, color: isAtm ? HIGHLIGHT : DIM, whiteSpace: 'nowrap',
                      }}>
                        {K.toLocaleString()}
                        {isAtm && <span style={{ fontSize: 10, color: HIGHLIGHT, marginLeft: 5, letterSpacing: '0.12em' }}>ATM</span>}
                      </td>
                    </tr>
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>

        {/* ─── PUTS panel (scroll horizontal) ─── */}
        <div ref={putsScrollRef} onScroll={syncScroll}
          style={{ flex: 1, overflow: 'auto', borderLeft: `1px solid ${BORDER}` }}>
          <table className="border-collapse" style={{ fontFamily: MONO, fontSize: 13, minWidth: 680 }}>
            <thead className="sticky top-0 z-10">
              <tr style={{ height: 24 }}>
                <th colSpan={12} style={{
                  background: RED_BG, padding: '3px 6px', textAlign: 'center',
                  fontFamily: MONO, fontSize: 11, fontWeight: 700, letterSpacing: '0.25em',
                  color: RED, borderBottom: `1px solid ${RED}`,
                }}>PUTS ▶</th>
              </tr>
              <tr style={{ background: SURFACE, height: 22 }}>
                {SIDE_HEADERS.map(h => (
                  <th key={`p-${h.label}`} style={{ ...thStyle, textAlign: 'right', color: h.label === 'Bid' ? GREEN : h.label === 'Ask' ? RED : GRAY, fontWeight: (h.label === 'Bid' || h.label === 'Ask') ? 700 : 400, fontSize: (h.label === 'Bid' || h.label === 'Ask') ? 11 : 10 }}>{h.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {filteredStrikes.map((K, idx) => {
                const p = puts.get(K);
                const isAtm = K === atm;
                const itmP = K > spot;
                const isH = false; /* hover via CSS */
                const pg = p?.greeks;
                const rowBg = isAtm ? ACCENT_BG : isH ? PANEL : idx % 2 === 0 ? BG : SURFACE;
                const dimP = (active: string) => itmP ? active : DIM;
                const posP = positionMap.get(`${K}:put`) ?? 0;
                return (
                  <React.Fragment key={K}>
                    <tr style={{ background: rowBg, borderBottom: `1px solid ${BORDER}`, height: 28 }}
                      className="chain-row">
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.bid_size} format={compactNum} color={dimP(GRAY)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.bid_iv} format={fmtPct} color={itmP ? GRAY : DIM} style={{ textAlign: 'right' }} />
                      <td style={{ padding: '0 8px', textAlign: 'right' }}>
                        <FlashButton green={GREEN} red={RED} mono={MONO} value={p?.bid} format={numFmt} baseColor={GREEN} dimColor={GREEN_DIM} hoverColor="#48e6a8" align="right"
                          onClick={() => p && addSpreadLegs(K, 'put', 'Sell to Open', p.bid, p)} />
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.mid} format={numFmt} color={dimP(WHITE)} style={{ textAlign: 'right' }} />
                      <td style={{ padding: '0 8px', textAlign: 'right' }}>
                        <FlashButton green={GREEN} red={RED} mono={MONO} value={p?.ask} format={numFmt} baseColor={RED} dimColor={RED_DIM} hoverColor="#ff8898" align="right"
                          onClick={() => p && addSpreadLegs(K, 'put', 'Buy to Open', p.ask, p)} />
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.ask_iv} format={fmtPct} color={itmP ? GRAY : DIM} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.ask_size} format={compactNum} color={dimP(GRAY)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={pg?.delta} format={fmtGreek2} color={dimP(CYAN)} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.iv} format={fmtPct} color={dimP(GRAY)} style={{ textAlign: 'right' }} />
                      <td style={cell({ textAlign: 'right', color: posP > 0 ? GREEN : posP < 0 ? RED : DIM })}>
                        {posP === 0 ? '--' : (posP > 0 ? `+${numFmt(posP)}` : numFmt(posP))}
                      </td>
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.volume_24h} format={compactNum} color={DIM} style={{ textAlign: 'right' }} />
                      <FlashCell green={GREEN} red={RED} mono={MONO} value={p?.open_interest} format={compactNum} color={DIM} style={{ textAlign: 'right' }} />
                    </tr>
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
          {filteredStrikes.length === 0 && (
            <div style={{ height: 140, display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: MONO, fontSize: 13, color: DIM }}>—</div>
          )}
        </div>
      </div>

      {/* ── Status bar ── */}
      <div style={{ overflowX: 'auto', flexShrink: 0, borderTop: `1px solid ${BORDER}` }}>
        <div style={{
          display: 'flex', justifyContent: 'space-between', alignItems: 'center',
          padding: '3px 12px', background: SURFACE,
          fontFamily: MONO, fontSize: 11, color: GRAY, minWidth: 480, whiteSpace: 'nowrap',
        }}>
          <span>{filteredStrikes.length} STRIKES </span>
          <span>CLICK <span style={{ color: GREEN }}>BID</span> TO SELL · CLICK <span style={{ color: RED }}>ASK</span> TO BUY</span>
        </div>
      </div>
    </div>
  );
});

export default OptionChainPanel;

/* GREEN_DIM / RED_DIM now come from useTheme() inside OptionChainPanel */
