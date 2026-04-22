import { useState, useCallback, useEffect } from 'react';
import { useMountEffect } from '../hooks/useMountEffect';
import { useCollateral } from '../hooks/useCollateral';
import { fmtPrice } from '../lib/format';
import type { CollateralBalance } from '../lib/types';
import { useTheme } from '../ThemeContext';

interface Props {
  userId: string | null;
  summary?: {
    cashBalance: number;
    equity: number;
    marginLocked: number;
    withdrawable: number;
  } | null;
}

export default function CollateralPanel({ userId, summary }: Props) {
  const { t: { BG, SURFACE, WHITE, DIM, GREEN, RED, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const { getBalance } = useCollateral();
  const [balance, setBalance] = useState<CollateralBalance | null>(null);

  const currentUserId = userId ?? '';

  const refresh = useCallback(async () => {
    if (summary) return;
    const b = await getBalance(currentUserId);
    if (b) setBalance(b);
  }, [summary, currentUserId, getBalance]);

  useMountEffect(() => { refresh(); });

  useEffect(() => {
    if (summary) {
      setBalance(prev => ({
        user: prev?.user ?? currentUserId,
        exists: true,
        cashBalance: summary.cashBalance,
        equity: summary.equity,
        marginLocked: summary.marginLocked,
        withdrawable: summary.withdrawable,
        marginState: prev?.marginState ?? 'normal',
      }));
    }
  }, [summary, currentUserId]);

  const marginState = balance?.marginState ?? 'normal';
  const stateColor = marginState === 'normal' ? GREEN
    : marginState === 'close_only' ? '#f5a623'
    : RED;

  return (
    <div style={{
      display: 'flex', flexDirection: 'column', gap: 10,
      height: '100%', boxSizing: 'border-box',
      padding: '12px 14px', background: BG, fontFamily: MONO, fontSize: 11,
    }}>
      {/* Header */}
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        paddingBottom: 8, borderBottom: `1px solid ${LINE}`,
      }}>
        <span style={{ fontSize: 11, fontWeight: 700, color: WHITE, letterSpacing: '0.08em' }}>
          COLLATERAL
        </span>
        <span style={{
          fontSize: 9, padding: '1px 6px', fontWeight: 600,
          color: stateColor, background: `${stateColor}18`,
          border: `1px solid ${stateColor}44`, letterSpacing: '0.06em',
        }}>
          {marginState.toUpperCase().replace(/_/g, ' ')}
        </span>
      </div>

      {/* Balance grid */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6 }}>
        {[
          { label: 'Cash Balance', value: balance?.cashBalance ?? 0 },
          { label: 'Account Equity', value: balance?.equity ?? 0 },
          { label: 'Margin Locked', value: balance?.marginLocked ?? 0, color: '#f5a623' },
          { label: 'Withdrawable', value: balance?.withdrawable ?? 0, color: GREEN },
        ].map(({ label, value, color }) => (
          <div key={label} style={{ padding: '6px 8px', background: SURFACE, borderRadius: 3 }}>
            <div style={{ fontSize: 9, color: DIM, letterSpacing: '0.06em', marginBottom: 2 }}>{label}</div>
            <div style={{ fontSize: 12, fontWeight: 700, color: color || WHITE }}>
              {fmtPrice(value)}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
