import React, { useState, useMemo, useCallback, useRef } from 'react';
import { useMountEffect } from '../hooks/useMountEffect';
import type { StrategyLeg, StrategyAnalysis } from '../lib/types';
import Select from './Select';

function fmtAmt(v: number): string {
  if (v === 0) return '$0';
  const abs = Math.abs(v);
  if (abs >= 1000) return '$' + v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return '$' + v.toFixed(2);
}
function fmtGrk(v: number): string {
  if (Math.abs(v) < 0.00005) return '0';
  return v.toFixed(4);
}

import { Plus, Trash2, RefreshCw, TrendingUp, TrendingDown, Minus, Settings } from 'lucide-react';
import PayoffDiagram from './PayoffDiagram';
import { useTheme } from '../ThemeContext';

interface Props {
  spot: number;
  strikes: number[];
  asset: string;
  onAssetChange: (asset: string) => void;
  onAnalyze: (legs: StrategyLeg[]) => Promise<StrategyAnalysis | null>;
  onExecuteStrategy: (legs: StrategyLeg[], analysis: StrategyAnalysis | null) => void;
  balance?: number | null;
}

type Category = 'Bullish' | 'Bearish' | 'Neutral' | 'Others';

interface StrategyDef {
  name: string;
  category: Category;
  legs: { offsetFromAtm: number; type: 'call' | 'put'; side: 'long' | 'short'; sizeMultiplier?: number }[];
  shape: [number, number][];
}

const STRATEGIES: StrategyDef[] = [
  /* ── Bullish ── */
  { name: 'Buy Call', category: 'Bullish',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'long' }],
    shape: [[0,70],[35,70],[50,50],[100,10]] },
  { name: 'Sell Put', category: 'Bullish',
    legs: [{ offsetFromAtm: 0, type: 'put', side: 'short' }],
    shape: [[0,90],[50,50],[65,30],[100,30]] },
  { name: 'Bull Call Spread', category: 'Bullish',
    legs: [{ offsetFromAtm: -1, type: 'call', side: 'long' }, { offsetFromAtm: 1, type: 'call', side: 'short' }],
    shape: [[0,70],[30,70],[50,50],[70,30],[100,30]] },
  { name: 'Bull Put Spread', category: 'Bullish',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'long' }, { offsetFromAtm: 1, type: 'put', side: 'short' }],
    shape: [[0,70],[30,70],[50,50],[70,30],[100,30]] },
  { name: 'Call Ratio Back Spread', category: 'Bullish',
    legs: [{ offsetFromAtm: -1, type: 'call', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'long', sizeMultiplier: 2 }],
    shape: [[0,50],[30,50],[45,70],[55,50],[100,10]] },
  { name: 'Bull Condor', category: 'Bullish',
    legs: [{ offsetFromAtm: -3, type: 'call', side: 'long' }, { offsetFromAtm: -1, type: 'call', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'short' }, { offsetFromAtm: 3, type: 'call', side: 'long' }],
    shape: [[0,65],[20,65],[35,35],[65,35],[80,65],[100,65]] },
  { name: 'Bull Butterfly', category: 'Bullish',
    legs: [{ offsetFromAtm: -2, type: 'call', side: 'long' }, { offsetFromAtm: 0, type: 'call', side: 'short', sizeMultiplier: 2 }, { offsetFromAtm: 2, type: 'call', side: 'long' }],
    shape: [[0,60],[25,60],[50,20],[75,60],[100,60]] },
  { name: 'Long Synthetic Future', category: 'Bullish',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'long' }, { offsetFromAtm: 0, type: 'put', side: 'short' }],
    shape: [[0,85],[50,50],[100,15]] },

  /* ── Bearish ── */
  { name: 'Buy Put', category: 'Bearish',
    legs: [{ offsetFromAtm: 0, type: 'put', side: 'long' }],
    shape: [[0,10],[50,50],[65,70],[100,70]] },
  { name: 'Sell Call', category: 'Bearish',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'short' }],
    shape: [[0,30],[35,30],[50,50],[100,90]] },
  { name: 'Bear Call Spread', category: 'Bearish',
    legs: [{ offsetFromAtm: -1, type: 'call', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'long' }],
    shape: [[0,30],[30,30],[50,50],[70,70],[100,70]] },
  { name: 'Bear Put Spread', category: 'Bearish',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'put', side: 'long' }],
    shape: [[0,30],[30,30],[50,50],[70,70],[100,70]] },
  { name: 'Put Ratio Back Spread', category: 'Bearish',
    legs: [{ offsetFromAtm: 1, type: 'put', side: 'short' }, { offsetFromAtm: -1, type: 'put', side: 'long', sizeMultiplier: 2 }],
    shape: [[0,10],[45,50],[55,70],[70,50],[100,50]] },
  { name: 'Bear Condor', category: 'Bearish',
    legs: [{ offsetFromAtm: -3, type: 'put', side: 'long' }, { offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'put', side: 'short' }, { offsetFromAtm: 3, type: 'put', side: 'long' }],
    shape: [[0,65],[20,65],[35,35],[65,35],[80,65],[100,65]] },
  { name: 'Bear Butterfly', category: 'Bearish',
    legs: [{ offsetFromAtm: -2, type: 'put', side: 'long' }, { offsetFromAtm: 0, type: 'put', side: 'short', sizeMultiplier: 2 }, { offsetFromAtm: 2, type: 'put', side: 'long' }],
    shape: [[0,60],[25,60],[50,20],[75,60],[100,60]] },
  { name: 'Short Synthetic Future', category: 'Bearish',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'short' }, { offsetFromAtm: 0, type: 'put', side: 'long' }],
    shape: [[0,15],[50,50],[100,85]] },

  /* ── Neutral ── */
  { name: 'Covered Call', category: 'Neutral',
    legs: [{ offsetFromAtm: 1, type: 'call', side: 'short' }],
    shape: [[0,90],[40,40],[55,25],[100,25]] },
  { name: 'Cash Secured Put', category: 'Neutral',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'short' }],
    shape: [[0,25],[45,25],[60,40],[100,90]] },
  { name: 'Short Straddle', category: 'Neutral',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'short' }, { offsetFromAtm: 0, type: 'put', side: 'short' }],
    shape: [[0,90],[50,15],[100,90]] },
  { name: 'Iron Butterfly', category: 'Neutral',
    legs: [{ offsetFromAtm: -2, type: 'put', side: 'long' }, { offsetFromAtm: 0, type: 'put', side: 'short' }, { offsetFromAtm: 0, type: 'call', side: 'short' }, { offsetFromAtm: 2, type: 'call', side: 'long' }],
    shape: [[0,60],[25,60],[50,20],[75,60],[100,60]] },
  { name: 'Short Strangle', category: 'Neutral',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'short' }],
    shape: [[0,90],[30,50],[50,20],[70,50],[100,90]] },
  { name: 'Short Iron Condor', category: 'Neutral',
    legs: [{ offsetFromAtm: -3, type: 'put', side: 'long' }, { offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'short' }, { offsetFromAtm: 3, type: 'call', side: 'long' }],
    shape: [[0,55],[20,55],[35,25],[65,25],[80,55],[100,55]] },
  { name: 'Jade Lizard', category: 'Neutral',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'short' }, { offsetFromAtm: 2, type: 'call', side: 'long' }],
    shape: [[0,85],[35,30],[55,30],[75,55],[100,55]] },
  { name: 'Reverse Jade Lizard', category: 'Neutral',
    legs: [{ offsetFromAtm: -2, type: 'put', side: 'long' }, { offsetFromAtm: -1, type: 'put', side: 'short' }, { offsetFromAtm: 1, type: 'call', side: 'short' }],
    shape: [[0,55],[25,55],[45,30],[65,30],[100,85]] },

  /* ── Others ── */
  { name: 'Long Straddle', category: 'Others',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'long' }, { offsetFromAtm: 0, type: 'put', side: 'long' }],
    shape: [[0,10],[50,85],[100,10]] },
  { name: 'Long Strangle', category: 'Others',
    legs: [{ offsetFromAtm: -1, type: 'put', side: 'long' }, { offsetFromAtm: 1, type: 'call', side: 'long' }],
    shape: [[0,10],[30,50],[50,80],[70,50],[100,10]] },
  { name: 'Long Iron Butterfly', category: 'Others',
    legs: [{ offsetFromAtm: -2, type: 'put', side: 'short' }, { offsetFromAtm: 0, type: 'put', side: 'long' }, { offsetFromAtm: 0, type: 'call', side: 'long' }, { offsetFromAtm: 2, type: 'call', side: 'short' }],
    shape: [[0,40],[25,40],[50,80],[75,40],[100,40]] },
  { name: 'Long Iron Condor', category: 'Others',
    legs: [{ offsetFromAtm: -3, type: 'put', side: 'short' }, { offsetFromAtm: -1, type: 'put', side: 'long' }, { offsetFromAtm: 1, type: 'call', side: 'long' }, { offsetFromAtm: 3, type: 'call', side: 'short' }],
    shape: [[0,45],[20,45],[35,75],[65,75],[80,45],[100,45]] },
  { name: 'Call Ratio Spread', category: 'Others',
    legs: [{ offsetFromAtm: -1, type: 'call', side: 'long' }, { offsetFromAtm: 1, type: 'call', side: 'short', sizeMultiplier: 2 }],
    shape: [[0,50],[35,50],[50,20],[65,50],[100,90]] },
  { name: 'Put Ratio Spread', category: 'Others',
    legs: [{ offsetFromAtm: 1, type: 'put', side: 'long' }, { offsetFromAtm: -1, type: 'put', side: 'short', sizeMultiplier: 2 }],
    shape: [[0,90],[35,50],[50,20],[65,50],[100,50]] },
  { name: 'Strip', category: 'Others',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'long' }, { offsetFromAtm: 0, type: 'put', side: 'long', sizeMultiplier: 2 }],
    shape: [[0,5],[50,85],[100,25]] },
  { name: 'Strap', category: 'Others',
    legs: [{ offsetFromAtm: 0, type: 'call', side: 'long', sizeMultiplier: 2 }, { offsetFromAtm: 0, type: 'put', side: 'long' }],
    shape: [[0,25],[50,85],[100,5]] },
];

const CATEGORIES: Category[] = ['Bullish', 'Bearish', 'Neutral', 'Others'];

/* ── Mini payoff SVG ── */
let _miniId = 0;
function PayoffMini({ shape, color = '#00d492' }: { shape: [number, number][]; color?: string }) {
  const [uid] = useState(() => `pm${_miniId++}`);
  const points = shape.map(([x, y]) => `${x},${y}`).join(' ');
  return (
    <svg viewBox="0 0 100 100" width="100%" height="100%" preserveAspectRatio="none" style={{ display: 'block' }}>
      <line x1="0" y1="50" x2="100" y2="50" stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
      <polyline points={points} fill="none" stroke={color} strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" />
      <defs>
        <clipPath id={`b-${uid}`}><rect x="0" y="50" width="100" height="50" /></clipPath>
        <clipPath id={`a-${uid}`}><rect x="0" y="0" width="100" height="50" /></clipPath>
      </defs>
      <polyline points={`0,50 ${points} 100,50`} fill="rgba(255,80,104,0.1)" stroke="none" clipPath={`url(#b-${uid})`} />
      <polyline points={`0,50 ${points} 100,50`} fill="rgba(0,212,146,0.1)" stroke="none" clipPath={`url(#a-${uid})`} />
    </svg>
  );
}

const SUPPORTED_ASSETS = ['BTC', 'ETH', 'SOL', 'HYPE', 'BNB', 'AVAX'];

/* ═══════════════════════════════════════════════════════════════
   STRATEGY BUILDER
═══════════════════════════════════════════════════════════════ */
const StrategyBuilder = React.memo(function StrategyBuilder({ spot, strikes, asset, onAssetChange, onAnalyze, onExecuteStrategy, balance }: Props) {
  const { t: { BG, SURFACE, PANEL, BORDER, BORDER2, MUTED, WHITE, GRAY, DIM, ACCENT, ACCENT_BG, GREEN, GREEN_BG, RED, RED_BG, HIGHLIGHT, CYAN, PURPLE, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';

  const CAT_META: Record<Category, { color: string; icon: React.ReactNode }> = {
    Bullish:  { color: GREEN,  icon: <TrendingUp  size={12} /> },
    Bearish:  { color: RED,    icon: <TrendingDown size={12} /> },
    Neutral:  { color: ACCENT, icon: <Minus size={12} /> },
    Others:   { color: PURPLE, icon: <Minus size={12} /> },
  };

  const inputStyle: React.CSSProperties = {
    background: MUTED, border: `1px solid ${LINE}`, color: WHITE,
    fontFamily: MONO, fontSize: 12, padding: '5px 8px', outline: 'none',
    cursor: 'pointer', borderRadius: 2, width: '100%',
  };

  const [legs, setLegs] = useState<StrategyLeg[]>([]);
  const [analysis, setAnalysis] = useState<StrategyAnalysis | null>(null);
  const [loading, setLoading] = useState(false);
  const [activeCategory, setActiveCategory] = useState<Category>('Bullish');
  const [selectedPreset, setSelectedPreset] = useState<string | null>(null);
  const [analyticsTab, setAnalyticsTab] = useState<'payoff' | 'greeks'>('payoff');
  const [customRatio, setCustomRatio] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const DEFAULT_SIZE = 0.1;

  const orderedStrikes = useMemo(() => [...strikes].sort((a, b) => a - b), [strikes]);

  const atmIdx = useMemo(() => {
    if (orderedStrikes.length === 0) return 0;
    let best = 0;
    for (let i = 1; i < orderedStrikes.length; i++) {
      if (Math.abs(orderedStrikes[i] - spot) < Math.abs(orderedStrikes[best] - spot)) best = i;
    }
    return best;
  }, [orderedStrikes, spot]);

  const filteredStrategies = useMemo(
    () => STRATEGIES.filter(s => s.category === activeCategory),
    [activeCategory],
  );

  const detectedName = useMemo(() => {
    if (legs.length === 0) return null;
    outer: for (const strat of STRATEGIES) {
      if (strat.legs.length !== legs.length) continue;
      const sorted = [...legs].sort((a, b) => a.strike - b.strike || a.option_type.localeCompare(b.option_type));
      const defSorted = [...strat.legs].sort((a, b) => a.offsetFromAtm - b.offsetFromAtm || a.type.localeCompare(b.type));
      for (let i = 0; i < sorted.length; i++) {
        if (sorted[i].option_type !== defSorted[i].type) continue outer;
        if (sorted[i].side !== defSorted[i].side) continue outer;
      }
      return strat.name;
    }
    return `Custom (${legs.length} leg${legs.length > 1 ? 's' : ''})`;
  }, [legs]);

  const loadPreset = useCallback((strat: StrategyDef) => {
    const maxOffset = Math.max(...strat.legs.map(l => Math.abs(l.offsetFromAtm)));
    if (orderedStrikes.length < maxOffset * 2 + 1) return;
    const built: StrategyLeg[] = strat.legs.map(l => {
      const idx = Math.max(0, Math.min(orderedStrikes.length - 1, atmIdx + l.offsetFromAtm));
      return {
        strike: orderedStrikes[idx],
        option_type: l.type,
        side: l.side,
        size: DEFAULT_SIZE * (l.sizeMultiplier ?? 1),
      };
    });
    setLegs(built);
    setSelectedPreset(strat.name);
    setAnalysis(null);
  }, [orderedStrikes, atmIdx]);

  const addLeg = () => {
    setLegs(prev => [...prev, {
      strike: orderedStrikes[atmIdx] || spot,
      option_type: 'call',
      side: 'long',
      size: DEFAULT_SIZE,
    }]);
    setSelectedPreset(null);
  };

  const removeLeg = (i: number) => {
    setLegs(prev => {
      const next = prev.filter((_, idx) => idx !== i);
      autoAnalyze(next);
      return next;
    });
    setSelectedPreset(null);
  };

  const analyzeRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const autoAnalyze = useCallback((nextLegs: StrategyLeg[]) => {
    if (analyzeRef.current) clearTimeout(analyzeRef.current);
    if (!nextLegs.length) { setAnalysis(null); return; }
    // Debounce 400ms so rapid slider drags don't spam the backend
    analyzeRef.current = setTimeout(async () => {
      setLoading(true);
      try {
        const r = await onAnalyze(nextLegs);
        setAnalysis(r);
      } finally {
        setLoading(false);
      }
    }, 400);
  }, [onAnalyze]);

  const updateLeg = (i: number, field: keyof StrategyLeg, value: any) => {
    setLegs(prev => {
      const u = [...prev];
      (u[i] as any)[field] = value;
      autoAnalyze(u);
      return u;
    });
    setSelectedPreset(null);
  };

  const clearAll = () => {
    setLegs([]);
    setSelectedPreset(null);
    setAnalysis(null);
  };

  const analyze = async () => {
    if (!legs.length) return;
    setLoading(true);
    try {
      const r = await onAnalyze(legs);
      setAnalysis(r);
    } finally {
      setLoading(false);
    }
  };

  const executeStrategy = () => {
    if (!analysis?.legs?.length) return;
    onExecuteStrategy(analysis.legs, analysis);
  };

  const [viewportW, setViewportW] = useState(typeof window !== 'undefined' ? window.innerWidth : 1280);
  useMountEffect(() => {
    const onResize = () => setViewportW(window.innerWidth);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  });

  const isMobile = viewportW < 860;
  const hasLegs = legs.length > 0;
  const catColor = CAT_META[activeCategory].color;
  const desktopPanelWidth = Math.min(620, Math.max(460, Math.floor(viewportW * 0.42)));
  const showDetectedName = Boolean(detectedName && (isMobile || desktopPanelWidth >= 540));

  return (
    <div style={{
      display: 'flex',
      flexDirection: isMobile ? 'column' : 'row',
      width: '100%',
      height: isMobile ? 'auto' : '100%',
      minHeight: isMobile ? undefined : '100%',
      overflow: isMobile ? 'visible' : 'hidden',
      background: BG,
      fontFamily: MONO,
    }}>

      {/* ══════════════════════════════════════════════
          LEFT PANEL — Strategy Picker + Legs
      ══════════════════════════════════════════════ */}
      <div style={{
        width: isMobile ? '100%' : desktopPanelWidth,
        flexShrink: 0,
        borderRight: isMobile ? 'none' : 'none',
        borderBottom: isMobile ? `1px solid ${LINE}` : 'none',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        background: BG,
      }}>

        {/* ── Header bar ── */}
        <div style={{
          display: 'flex', alignItems: 'center',
          height: 44, flexShrink: 0,
          borderBottom: `1px solid ${LINE}`,
          background: PANEL,
          overflow: 'hidden',
          minWidth: 0,
        }}>
          {/* Asset selector — shrinks gracefully */}
          <div style={{
            display: 'flex', alignItems: 'center',
            borderRight: `1px solid ${LINE}`,
            height: '100%', padding: '0 2px 0 8px', gap: 0, flexShrink: 0,
          }}>
            {SUPPORTED_ASSETS.map(a => (
              <button
                key={a}
                onClick={() => { onAssetChange(a); setAnalysis(null); setLegs([]); setSelectedPreset(null); }}
                style={{
                  fontFamily: MONO, fontSize: 10, fontWeight: asset === a ? 700 : 500,
                  padding: '4px 6px', borderRadius: 3, cursor: 'pointer', border: 'none',
                  background: asset === a ? ACCENT_BG : 'transparent',
                  color: asset === a ? ACCENT : DIM,
                  letterSpacing: '0.03em',
                  transition: 'all 0.15s',
                  whiteSpace: 'nowrap',
                }}
                onMouseEnter={e => { if (asset !== a) e.currentTarget.style.color = GRAY; }}
                onMouseLeave={e => { if (asset !== a) e.currentTarget.style.color = DIM; }}
              >
                {a}
              </button>
            ))}
          </div>

          {/* Spot price — takes remaining space, clips if too narrow */}
          <div style={{
            padding: '0 10px', display: 'flex', alignItems: 'center', gap: 6,
            flex: '0 0 auto',
            minWidth: 138,
            overflow: 'visible',
          }}>
            <span style={{ fontSize: 9, color: DIM, letterSpacing: '0.1em', flexShrink: 0 }}>SPOT</span>
            <span style={{
              fontSize: 15, fontWeight: 700, color: WHITE, letterSpacing: '-0.01em',
              whiteSpace: 'nowrap',
            }}>
              {spot > 0 ? '$' + spot.toLocaleString('en-US', { maximumFractionDigits: 0 }) : '—'}
            </span>
          </div>

          {/* Detected strategy name — only shown if space allows */}
          {showDetectedName && (
            <div style={{
              padding: '3px 10px',
              background: ACCENT_BG,
              borderLeft: `1px solid ${LINE}`,
              height: '100%',
              display: 'flex', alignItems: 'center',
              flex: '1 1 0',
              minWidth: 0,
              overflow: 'hidden',
            }}>
              <span style={{
                fontSize: 10, color: ACCENT, fontWeight: 600, letterSpacing: '0.04em',
                overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
              }}>
                {detectedName}
              </span>
            </div>
          )}
        </div>

        {/* ── Category tabs ── */}
        <div style={{
          display: 'flex',
          borderBottom: `1px solid ${LINE}`,
          background: MUTED,
          flexShrink: 0,
          overflow: 'hidden',
          minWidth: 0,
        }}>
          {CATEGORIES.map(cat => {
            const active = activeCategory === cat;
            const meta = CAT_META[cat];
            return (
              <button
                key={cat}
                onClick={() => setActiveCategory(cat)}
                style={{
                  flex: 1,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 5,
                  height: 36,
                  fontFamily: MONO, fontSize: 10, fontWeight: active ? 700 : 500,
                  letterSpacing: '0.06em',
                  cursor: 'pointer',
                  background: 'transparent',
                  border: 'none',
                  borderBottom: active ? `2px solid ${meta.color}` : '2px solid transparent',
                  color: active ? meta.color : DIM,
                  transition: 'all 0.15s',
                }}
              >
                <span style={{ color: active ? meta.color : DIM, opacity: active ? 1 : 0.5 }}>
                  {meta.icon}
                </span>
                {cat.toUpperCase()}
              </button>
            );
          })}
        </div>

        {/* ── Strategy grid (scrollable, shares flex space) ── */}
        <div style={{
          flex: '0 1 auto',
          maxHeight: isMobile ? '42vh' : '48vh',
          minHeight: 120,
          overflowY: 'auto',
          borderBottom: `1px solid ${LINE}`,
          background: BG,
        }}>
        <div style={{
          padding: 10,
          display: 'grid',
          gridTemplateColumns: `repeat(auto-fill, minmax(${isMobile ? 150 : 130}px, 1fr))`,
          gap: 8,
        }}>
          {filteredStrategies.map(strat => {
            const isSelected = selectedPreset === strat.name;
            return (
              <button
                key={strat.name}
                onClick={() => loadPreset(strat)}
                style={{
                  display: 'flex', flexDirection: 'column', alignItems: 'center',
                  padding: '14px 10px 12px',
                  borderRadius: 4,
                  cursor: 'pointer',
                  background: isSelected ? ACCENT_BG : 'transparent',
                  border: `1px solid ${isSelected ? ACCENT : LINE}`,
                  transition: 'all 0.15s',
                }}
                onMouseEnter={e => {
                  if (!isSelected) {
                    e.currentTarget.style.background = SURFACE;
                    e.currentTarget.style.borderColor = LINE;
                  }
                }}
                onMouseLeave={e => {
                  if (!isSelected) {
                    e.currentTarget.style.background = 'transparent';
                    e.currentTarget.style.borderColor = LINE;
                  }
                }}
              >
                <div style={{ width: '100%', height: 58, marginBottom: 10 }}>
                  <PayoffMini shape={strat.shape} color={isSelected ? ACCENT : catColor} />
                </div>
                <span style={{
                  fontSize: 10, fontWeight: isSelected ? 700 : 500,
                  color: isSelected ? ACCENT : GRAY,
                  textAlign: 'center', lineHeight: 1.4,
                  letterSpacing: '0.04em',
                }}>
                  {strat.name.toUpperCase()}
                </span>
              </button>
            );
          })}
        </div>
        </div>

        {/* ── Legs table header ── */}
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '0 14px', height: 36, flexShrink: 0,
          borderBottom: `1px solid ${LINE}`,
          background: PANEL,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <span style={{ fontSize: 10, color: WHITE, fontWeight: 600, letterSpacing: '0.1em' }}>
              STRATEGY LEGS
            </span>
            {hasLegs && (
              <span style={{
                fontSize: 10, fontWeight: 700, color: ACCENT,
                background: ACCENT_BG, padding: '1px 6px', borderRadius: 2,
              }}>
                {legs.length}
              </span>
            )}
          </div>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            {/* Settings gear */}
            <div style={{ position: 'relative' }}>
              <button
                onClick={() => setSettingsOpen(v => !v)}
                style={{
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  background: settingsOpen ? ACCENT_BG : 'transparent',
                  border: `1px solid ${settingsOpen ? ACCENT : LINE}`,
                  color: settingsOpen ? ACCENT : DIM,
                  borderRadius: 2, padding: 4, cursor: 'pointer',
                }}
              >
                <Settings size={12} />
              </button>
              {settingsOpen && (
                <div style={{
                  position: 'absolute', top: '100%', right: 0, marginTop: 4, zIndex: 50,
                  background: PANEL, border: `1px solid ${LINE}`, borderRadius: 4,
                  padding: '10px 14px', minWidth: 200, boxShadow: '0 4px 12px rgba(0,0,0,0.4)',
                }}>
                  <label style={{
                    display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                    gap: 10, cursor: 'pointer', fontFamily: MONO, fontSize: 10, color: WHITE,
                    userSelect: 'none',
                  }}>
                    Custom Ratio Multiplier
                    <input
                      type="checkbox" checked={customRatio}
                      onChange={e => setCustomRatio(e.target.checked)}
                      style={{ accentColor: ACCENT, width: 14, height: 14, cursor: 'pointer' }}
                    />
                  </label>
                  <div style={{ fontSize: 9, color: DIM, marginTop: 4, lineHeight: 1.5 }}>
                    When enabled, you can edit the ratio per leg (e.g. 2x for ratio spreads).
                  </div>
                </div>
              )}
            </div>
            {hasLegs && (
              <button
                onClick={clearAll}
                style={{
                  fontFamily: MONO, fontSize: 9, color: DIM,
                  background: 'transparent', border: `1px solid ${LINE}`,
                  padding: '3px 8px', cursor: 'pointer', borderRadius: 2,
                  letterSpacing: '0.06em',
                }}
                onMouseEnter={e => { e.currentTarget.style.color = RED; e.currentTarget.style.borderColor = 'rgba(255,80,104,0.4)'; }}
                onMouseLeave={e => { e.currentTarget.style.color = DIM; e.currentTarget.style.borderColor = LINE; }}
              >
                CLEAR
              </button>
            )}
            <button
              onClick={addLeg}
              style={{
                display: 'flex', alignItems: 'center', gap: 4,
                fontFamily: MONO, fontSize: 9, color: GREEN,
                background: GREEN_BG,
                border: `1px solid rgba(0,212,146,0.2)`,
                padding: '3px 8px', cursor: 'pointer', borderRadius: 2,
                letterSpacing: '0.06em',
              }}
            >
              <Plus size={10} /> ADD LEG
            </button>
          </div>
        </div>

        {/* ── Leg rows (scrollable) ── */}
        <div style={{ flex: '1 1 0', minHeight: 80, overflowY: 'auto', background: BG }}>
          {!hasLegs ? (
            <div style={{
              display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
              height: '100%', padding: 24, textAlign: 'center', gap: 8,
            }}>
              <span style={{ fontSize: 11, color: DIM, letterSpacing: '0.06em' }}>
                SELECT A PRESET ABOVE
              </span>
              <span style={{ fontSize: 10, color: DIM, opacity: 0.6, lineHeight: 1.6 }}>
                Or add legs manually to build a custom strategy
              </span>
            </div>
          ) : (
            <>
              {/* Column headers */}
              <div style={{
                display: 'grid', gridTemplateColumns: '64px 60px 1fr 72px 28px',
                gap: 6, padding: '5px 14px',
                fontSize: 9, color: DIM, letterSpacing: '0.08em',
                background: SURFACE, borderBottom: `1px solid ${LINE}`,
              }}>
                <span>B / S</span><span>TYPE</span><span>STRIKE</span><span style={{ textAlign: 'right' }}>RATIO</span><span />
              </div>

              {legs.map((leg, i) => (
                <div
                  key={i}
                  style={{
                    display: 'grid', gridTemplateColumns: '64px 60px 1fr 72px 28px',
                    gap: 6, alignItems: 'center',
                    padding: '7px 14px',
                    borderBottom: `1px solid ${LINE}`,
                    background: i % 2 === 0 ? 'transparent' : MUTED,
                  }}
                >
                  {/* B/S toggle */}
                  <button
                    onClick={() => updateLeg(i, 'side', leg.side === 'long' ? 'short' : 'long')}
                    style={{
                      fontFamily: MONO, fontSize: 10, fontWeight: 700,
                      padding: '4px 0', borderRadius: 2, cursor: 'pointer',
                      background: leg.side === 'long' ? GREEN_BG : RED_BG,
                      color: leg.side === 'long' ? GREEN : RED,
                      border: `1px solid ${leg.side === 'long' ? GREEN : RED}`,
                      textAlign: 'center', width: '100%', letterSpacing: '0.04em',
                    }}
                  >
                    {leg.side === 'long' ? 'BUY' : 'SELL'}
                  </button>

                  {/* Call/Put toggle */}
                  <button
                    onClick={() => updateLeg(i, 'option_type', leg.option_type === 'call' ? 'put' : 'call')}
                    style={{
                      fontFamily: MONO, fontSize: 10, fontWeight: 600,
                      padding: '4px 0', borderRadius: 2, cursor: 'pointer',
                      background: SURFACE,
                      color: leg.option_type === 'call' ? CYAN : HIGHLIGHT,
                      border: `1px solid ${LINE}`,
                      textAlign: 'center', width: '100%', letterSpacing: '0.04em',
                    }}
                  >
                    {leg.option_type === 'call' ? 'CALL' : 'PUT'}
                  </button>

                  {/* Strike */}
                  <Select
                    value={String(leg.strike)}
                    onChange={v => updateLeg(i, 'strike', parseFloat(v))}
                    options={orderedStrikes.map(K => ({
                      value: String(K),
                      label: `$${K.toLocaleString()}${K === orderedStrikes[atmIdx] ? ' (ATM)' : ''}`,
                    }))}
                  />

                  {/* Ratio */}
                  {(() => {
                    const ratio = DEFAULT_SIZE > 0 ? Math.round((leg.size / DEFAULT_SIZE) * 10) / 10 : 1;
                    if (customRatio) {
                      return (
                        <input
                          type="number" step="0.1" min="0.1"
                          value={ratio}
                          onChange={e => {
                            const newRatio = parseFloat(e.target.value) || 1;
                            updateLeg(i, 'size', DEFAULT_SIZE * newRatio);
                          }}
                          style={{ ...inputStyle, textAlign: 'right', width: '100%' }}
                        />
                      );
                    }
                    return (
                      <div style={{
                        fontFamily: MONO, fontSize: 11, fontWeight: 600,
                        textAlign: 'right', color: WHITE, padding: '4px 8px',
                      }}>
                        {ratio}x
                      </div>
                    );
                  })()}

                  {/* Delete */}
                  <button
                    onClick={() => removeLeg(i)}
                    style={{
                      display: 'flex', alignItems: 'center', justifyContent: 'center',
                      color: DIM, background: 'none', border: 'none', cursor: 'pointer', padding: 0,
                      borderRadius: 2, width: 24, height: 24,
                    }}
                    onMouseEnter={e => (e.currentTarget.style.color = RED)}
                    onMouseLeave={e => (e.currentTarget.style.color = DIM)}
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))}
            </>
          )}
        </div>

        {/* ── Analyze button (sticky bottom) ── */}
        <div style={{
          padding: '10px 14px',
          borderTop: `1px solid ${LINE}`,
          background: PANEL,
          flexShrink: 0,
        }}>
          <button
            onClick={analyze}
            disabled={!hasLegs || loading}
            style={{
              width: '100%',
              display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8,
              fontFamily: MONO, fontSize: 11, fontWeight: 700, letterSpacing: '0.08em',
              padding: '10px 0', cursor: !hasLegs || loading ? 'not-allowed' : 'pointer',
              borderRadius: 3,
              background: !hasLegs ? SURFACE : loading ? SURFACE : GREEN_BG,
              color: !hasLegs ? DIM : loading ? DIM : GREEN,
              border: `1px solid ${!hasLegs ? LINE : loading ? LINE : GREEN}`,
              transition: 'all 0.2s',
            }}
            onMouseEnter={e => {
              if (hasLegs && !loading) {
                e.currentTarget.style.background = GREEN_BG;
                e.currentTarget.style.borderColor = GREEN;
              }
            }}
            onMouseLeave={e => {
              if (hasLegs && !loading) {
                e.currentTarget.style.background = GREEN_BG;
                e.currentTarget.style.borderColor = GREEN;
              }
            }}
          >
            {loading
              ? <><RefreshCw size={13} style={{ animation: 'spin 1s linear infinite' }} /> ANALYZING…</>
              : <>ANALYZE STRATEGY</>
            }
          </button>
          {analysis && (() => {
            const strategyMarginExceeds = balance != null && analysis.margin_required > balance;
            return (
              <>
                {strategyMarginExceeds && (
                  <div style={{
                    padding: '5px 8px', marginTop: 8, borderRadius: 3,
                    background: 'rgba(255,23,68,0.1)', border: `1px solid rgba(255,23,68,0.3)`,
                    fontFamily: MONO, fontSize: 10, color: RED,
                  }}>
                    Insufficient balance — margin required ({fmtAmt(analysis.margin_required)}) exceeds deposited funds ({fmtAmt(balance!)}).
                  </div>
                )}
                <button
                  onClick={executeStrategy}
                  disabled={strategyMarginExceeds}
                  style={{
                    width: '100%',
                    marginTop: 8,
                    display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8,
                    fontFamily: MONO, fontSize: 11, fontWeight: 700, letterSpacing: '0.08em',
                    padding: '10px 0', cursor: strategyMarginExceeds ? 'not-allowed' : 'pointer',
                    borderRadius: 3,
                    background: strategyMarginExceeds ? SURFACE : ACCENT_BG,
                    color: strategyMarginExceeds ? DIM : ACCENT,
                    border: `1px solid ${strategyMarginExceeds ? DIM : ACCENT}`,
                    opacity: strategyMarginExceeds ? 0.6 : 1,
                    transition: 'all 0.2s',
                  }}
                >
                  EXECUTE STRATEGY
                </button>
              </>
            );
          })()}
        </div>
      </div>


      {/* ══════════════════════════════════════════════
          RIGHT PANEL — Analytics
      ══════════════════════════════════════════════ */}
      <div style={{
        flex: isMobile ? 'none' : 1,
        minWidth: 0,
        minHeight: isMobile ? 500 : 0,
        display: 'flex',
        flexDirection: 'column',
        overflow: isMobile ? 'visible' : 'hidden',
        background: BG,
        borderLeft: isMobile ? 'none' : `1px solid ${LINE}`,
        borderTop: isMobile ? `1px solid ${LINE}` : 'none',
      }}>

        {analysis ? (
          <>
            {/* ── Metrics bar ── */}
            <div style={{
              display: 'flex',
              borderBottom: `1px solid ${LINE}`,
              flexShrink: 0,
              background: PANEL,
              overflow: 'hidden',
              minWidth: 0,
            }}>
              {(() => {
                const profit = analysis.max_profit;
                const loss   = analysis.max_loss;
                const rr = profit != null && loss != null && loss > 0 && profit > 0
                  ? (() => { const r = profit / loss; return r >= 1 ? `${r.toFixed(1)}:1` : `1:${(1/r).toFixed(1)}`; })()
                  : '—';
                const bkevens = [...new Set(analysis.breakevens.map(b => Math.round(b)))];

                const cells: { label: string; value: string; color: string; accent: string }[] = [
                  {
                    label: 'MAX PROFIT',
                    value: profit !== null ? fmtAmt(profit) : '∞',
                    color: profit !== null && profit > 0 ? GREEN : DIM,
                    accent: profit !== null && profit > 0 ? GREEN : 'transparent',
                  },
                  {
                    label: 'MAX LOSS',
                    value: loss !== null ? fmtAmt(loss) : '∞',
                    color: loss !== null && loss > 0 ? RED : DIM,
                    accent: loss !== null && loss > 0 ? RED : 'transparent',
                  },
                  { label: 'REWARD / RISK', value: rr, color: HIGHLIGHT, accent: 'transparent' },
                  {
                    label: bkevens.length > 1 ? 'BREAKEVENS' : 'BREAKEVEN',
                    value: bkevens.length > 0 ? bkevens.map(b => '$' + b.toLocaleString('en-US')).join(' / ') : '—',
                    color: bkevens.length > 0 ? CYAN : DIM,
                    accent: 'transparent',
                  },
                  { label: 'MARGIN REQ', value: fmtAmt(analysis.margin_required), color: HIGHLIGHT, accent: 'transparent' },
                ];

                return cells.map((c, i) => {
                  const isBreakevenCell = c.label.includes('BREAKEVEN');
                  return (
                  <div key={c.label} style={{
                    flex: 1, minWidth: 0,
                    padding: '10px 14px',
                    borderRight: i < cells.length - 1 ? `1px solid ${LINE}` : 'none',
                    borderTop: `2px solid ${c.accent}`,
                    overflow: 'hidden',
                  }}>
                    <div style={{ fontSize: 9, color: DIM, letterSpacing: '0.1em', marginBottom: 4, whiteSpace: 'nowrap' }}>
                      {c.label}
                    </div>
                    <div style={{
                      fontSize: isBreakevenCell ? 14 : 16,
                      fontWeight: 700,
                      color: c.color,
                      lineHeight: isBreakevenCell ? 1.25 : undefined,
                      whiteSpace: isBreakevenCell ? 'normal' : 'nowrap',
                      overflow: isBreakevenCell ? 'visible' : 'hidden',
                      textOverflow: isBreakevenCell ? 'clip' : 'ellipsis',
                    }}>
                      {c.value}
                    </div>
                  </div>
                )});
              })()}
            </div>

            {/* ── Greeks bar ── */}
            <div style={{
              display: 'flex', alignItems: 'center',
              padding: '0 20px', height: 40,
              borderBottom: `1px solid ${LINE}`,
              background: BG,
              flexShrink: 0, gap: 28,
            }}>
              {[
                { sym: 'Δ  Delta',   value: fmtGrk(analysis.net_greeks.delta),  color: CYAN },
                { sym: 'Γ  Gamma',   value: fmtGrk(analysis.net_greeks.gamma),  color: GREEN },
                { sym: 'Θ  Theta',   value: fmtGrk(analysis.net_greeks.theta),  color: HIGHLIGHT },
                { sym: 'ν  Vega',    value: fmtGrk(analysis.net_greeks.vega),   color: PURPLE },
              ].map(g => (
                <div key={g.sym} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ fontSize: 10, color: DIM, letterSpacing: '0.06em' }}>{g.sym}</span>
                  <span style={{ fontSize: 13, fontWeight: 600, color: g.value === '0' ? DIM : g.color }}>
                    {g.value}
                  </span>
                </div>
              ))}
            </div>

            {/* ── Tabs ── */}
            <div style={{
              display: 'flex', borderBottom: `1px solid ${LINE}`,
              background: PANEL, flexShrink: 0,
            }}>
              {(['payoff', 'greeks'] as const).map(tab => (
                <button
                  key={tab}
                  onClick={() => setAnalyticsTab(tab)}
                  style={{
                    fontFamily: MONO, fontSize: 10, letterSpacing: '0.08em',
                    padding: '0 20px', height: 36, cursor: 'pointer',
                    color: analyticsTab === tab ? ACCENT : GRAY,
                    background: 'transparent', border: 'none',
                    borderBottom: analyticsTab === tab ? `2px solid ${ACCENT}` : '2px solid transparent',
                    fontWeight: analyticsTab === tab ? 700 : 400,
                    transition: 'all 0.15s',
                  }}
                >
                  {tab === 'payoff' ? 'PAYOFF DIAGRAM' : 'LEG GREEKS'}
                </button>
              ))}
            </div>

            {/* ── Content ── */}
            <div style={{
              flex: 1, minHeight: 0,
              overflow: analyticsTab === 'payoff' ? 'hidden' : 'auto',
              padding: analyticsTab === 'payoff' ? 0 : '14px 16px',
              display: 'flex', flexDirection: 'column',
            }}>
              {analyticsTab === 'payoff' && (
                <div style={{ flex: 1, minHeight: 0 }}>
                  <PayoffDiagram
                    data={analysis.payoff_curve}
                    spot={spot}
                    breakevens={analysis.breakevens}
                  />
                </div>
              )}

              {analyticsTab === 'greeks' && (
                <div style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))',
                  gap: 10,
                }}>
                  {analysis.legs.map((leg, i) => (
                    <div key={i} style={{
                      padding: '14px 16px',
                      background: SURFACE,
                      border: `1px solid ${LINE}`,
                      borderRadius: 3,
                      borderLeft: `3px solid ${leg.side === 'long' ? GREEN : RED}`,
                    }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
                        <span style={{
                          fontSize: 9, fontWeight: 700, padding: '2px 7px', borderRadius: 2,
                          background: leg.side === 'long' ? GREEN_BG : RED_BG,
                          color: leg.side === 'long' ? GREEN : RED,
                          border: `1px solid ${leg.side === 'long' ? GREEN : RED}`,
                          letterSpacing: '0.04em',
                        }}>
                          {leg.side === 'long' ? 'BUY' : 'SELL'}
                        </span>
                        <span style={{ fontSize: 12, color: WHITE, fontWeight: 600 }}>
                          ${leg.strike.toLocaleString()} {leg.option_type.toUpperCase()}
                        </span>
                        <span style={{ fontSize: 10, color: DIM, marginLeft: 'auto' }}>×{leg.size}</span>
                      </div>
                      <div style={{ fontSize: 10, color: DIM, lineHeight: 1.6 }}>
                        Contributes to net portfolio Greeks shown above
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        ) : (
          /* ── Empty state ── */
          <div style={{
            flex: 1,
            display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center',
            gap: 12, textAlign: 'center', padding: 40,
          }}>
            <div style={{ fontSize: 13, fontWeight: 600, color: GRAY, letterSpacing: '0.08em' }}>
              NO ANALYSIS YET
            </div>
            <div style={{ fontSize: 11, color: DIM, maxWidth: 300, lineHeight: 1.7 }}>
              Select a preset strategy or build your own,
              then click <span style={{ color: GREEN }}>Analyze Strategy</span> to see
              payoff, Greeks, and risk metrics.
            </div>
          </div>
        )}
      </div>

      <style>{`
        @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
      `}</style>
    </div>
  );
});

export default StrategyBuilder;
