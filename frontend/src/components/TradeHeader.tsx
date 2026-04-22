import React from 'react';
import { Sun, Moon } from 'lucide-react';
import { useTheme } from '../ThemeContext';


interface Props {
  activeTab: string;
  onTabChange: (tab: string) => void;
  walletAddress?: string | null;
  privyReady?: boolean;
  agentWalletRegistering?: boolean;
  onConnectWallet?: () => void;
  connectWallet?: () => void;
  equity?: number | null;
  withdrawable?: number | null;
}

const TABS = [
  { id: 'trade',     label: 'TRADE'     },
  { id: 'strategy',  label: 'STRATEGY'  },
  { id: 'portfolio', label: 'PORTFOLIO' },
];

function truncateAddress(addr: string): string {
  return addr.slice(0, 4) + '...' + addr.slice(-4);
}

export default React.memo(function TradeHeader({
  activeTab,
  onTabChange,
  walletAddress = null,
  privyReady = true,
  agentWalletRegistering = false,
  onConnectWallet,
  connectWallet,
}: Props) {
  const { t: { SURFACE, PANEL, BORDER, WHITE, GRAY, ACCENT, GREEN, MONO, DIM }, mode, toggle } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const handleConnectWallet = onConnectWallet ?? connectWallet ?? (() => {});

  return (
    <header className="select-none shrink-0" style={{ background: PANEL, borderBottom: `1px solid ${LINE}` }}>
      <div style={{
        display: 'flex', alignItems: 'stretch', height: 40,
        overflowX: 'auto', whiteSpace: 'nowrap',
      }}>
        {/* Logo */}
        <a href="/" style={{
          display: 'flex', alignItems: 'center', gap: 6, padding: '0 12px',
          borderRight: `1px solid ${LINE}`, flexShrink: 0, background: SURFACE,
          textDecoration: 'none', cursor: 'pointer',
        }}>
          <img src="/logo.svg" alt="Perennia" style={{ width: 24, height: 24, borderRadius: 3 }} />
          <span className="header-brand" style={{ fontFamily: MONO, fontSize: 13, fontWeight: 700, color: WHITE, letterSpacing: '0.14em' }}>
            PERENNIA
          </span>
        </a>

        {/* Nav tabs */}
        {TABS.map(({ id, label }) => {
          const active = activeTab === id
            || (id === 'strategy' && activeTab === 'strategies');
          return (
            <button key={id} onClick={() => onTabChange(id)} style={{
              display: 'flex', alignItems: 'center', gap: 6, padding: '0 14px',
              fontFamily: MONO, fontSize: 11, letterSpacing: '0.08em',
              color: active ? ACCENT : GRAY,
              background: active ? 'linear-gradient(180deg, rgba(0,229,255,0.18), rgba(0,229,255,0.07))' : 'transparent',
              cursor: 'pointer',
              border: 'none',
              borderRight: `1px solid ${LINE}`,
              boxShadow: active ? 'inset 0 -2px 0 rgba(0,229,255,0.72)' : 'none',
              flexShrink: 0,
            }}
              onMouseEnter={e => { if (!active) (e.currentTarget as HTMLElement).style.background = SURFACE; }}
              onMouseLeave={e => { if (!active) (e.currentTarget as HTMLElement).style.background = 'transparent'; }}
            >
              <span>{label}</span>
            </button>
          );
        })}

        <div style={{ flex: 1, minWidth: 8 }} />

        {/* Theme toggle */}
        <div style={{
          display: 'flex', alignItems: 'center', padding: '0 8px',
          borderLeft: `1px solid ${LINE}`, flexShrink: 0,
        }}>
          <button onClick={toggle} aria-label="Toggle theme" style={{
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            background: 'transparent', border: 'none', padding: 0,
            color: GRAY, cursor: 'pointer', transition: 'color 0.15s',
          }}
            onMouseEnter={e => { (e.currentTarget as HTMLElement).style.color = ACCENT; }}
            onMouseLeave={e => { (e.currentTarget as HTMLElement).style.color = GRAY; }}
          >
            {mode === 'light' ? <Moon size={14} /> : <Sun size={14} />}
          </button>
        </div>

        {/* Connect Wallet / Account */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '0 14px', borderLeft: `1px solid ${LINE}` }}>
          {/* Agent wallet setup indicator — pulsing while registering */}
          {walletAddress && agentWalletRegistering && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
              <div style={{
                width: 6, height: 6, borderRadius: '50%',
                background: ACCENT,
                boxShadow: `0 0 6px ${ACCENT}`,
                animation: 'pulse 1.2s ease-in-out infinite',
              }} />
              <span style={{ fontFamily: MONO, fontSize: 9, color: ACCENT, letterSpacing: '0.06em' }}>
                SETTING UP…
              </span>
            </div>
          )}

          {walletAddress ? (
            <button onClick={handleConnectWallet} style={{
              display: 'flex', alignItems: 'center', gap: 8,
              fontFamily: MONO, fontSize: 11, cursor: 'pointer',
              background: 'transparent', border: 'none', padding: 0,
            }}>
              <div style={{
                width: 7, height: 7, borderRadius: '50%',
                background: agentWalletRegistering ? ACCENT : GREEN,
                boxShadow: `0 0 6px ${agentWalletRegistering ? ACCENT : GREEN}`,
              }} />
              <span style={{ color: WHITE, fontWeight: 600 }}>
                {truncateAddress(walletAddress)}
              </span>
            </button>
          ) : (
            <button
              onClick={handleConnectWallet}
              disabled={!privyReady}
              style={{
                fontFamily: MONO, fontSize: 11, fontWeight: 600, letterSpacing: '0.06em',
                padding: '5px 14px', cursor: privyReady ? 'pointer' : 'default',
                background: 'rgba(0,229,255,0.08)', color: privyReady ? ACCENT : '#4a5568',
                border: `1px solid ${privyReady ? 'rgba(0,229,255,0.3)' : 'rgba(74,85,104,0.3)'}`,
                borderRadius: 3, transition: 'all 0.12s',
              }}
              onMouseEnter={e => { if (privyReady) { (e.currentTarget as HTMLElement).style.background = 'rgba(0,229,255,0.15)'; (e.currentTarget as HTMLElement).style.borderColor = 'rgba(0,229,255,0.5)'; } }}
              onMouseLeave={e => { if (privyReady) { (e.currentTarget as HTMLElement).style.background = 'rgba(0,229,255,0.08)'; (e.currentTarget as HTMLElement).style.borderColor = 'rgba(0,229,255,0.3)'; } }}
            >
              {privyReady ? 'Connect Wallet' : 'Loading…'}
            </button>
          )}
        </div>
      </div>
    </header>
  );
});
