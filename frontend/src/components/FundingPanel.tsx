import { useState, useCallback } from 'react';
import { useMountEffect } from '../hooks/useMountEffect';
import { useFundingData } from '../hooks/useFunding';
import type { FundingRate } from '../lib/types';
import { fmtPrice } from '../lib/format';
import { useTheme } from '../ThemeContext';

interface Props {
  asset?: string;
}

export default function FundingPanel({ asset = 'BTC' }: Props) {
  const { t: { BG, SURFACE, BORDER, WHITE, GRAY, DIM, GREEN, RED, ACCENT, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';
  const { getFundingRates, loading } = useFundingData();
  const [rates, setRates] = useState<FundingRate[]>([]);
  const [nextSettlement, setNextSettlement] = useState(0);

  const refresh = useCallback(async () => {
    const data = await getFundingRates(asset);
    if (data) {
      setRates(data.rates);
      setNextSettlement(data.next_settlement_in);
    }
  }, [getFundingRates, asset]);

  useMountEffect(() => { refresh(); });

  const fmtTime = (s: number) => {
    const m = Math.floor(s / 60);
    const sec = s % 60;
    return `${m}m ${sec}s`;
  };

  return (
    <div style={{
      display: 'flex', flexDirection: 'column', gap: 8,
      height: 'auto', boxSizing: 'border-box',
      padding: '12px 14px', background: BG, fontFamily: MONO, fontSize: 11,
    }}>
      <div style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        paddingBottom: 8, borderBottom: `1px solid ${LINE}`,
      }}>
        <span style={{ fontSize: 11, fontWeight: 700, color: WHITE, letterSpacing: '0.08em' }}>
          FUNDING RATES
        </span>
        <span style={{ fontSize: 10, color: ACCENT }}>
          Next: {fmtTime(nextSettlement)}
        </span>
      </div>

      {rates.length === 0 && !loading && (
        <div style={{ padding: 12, textAlign: 'center', color: DIM, fontSize: 10 }}>
          No funding data available
        </div>
      )}

      {rates.length > 0 && (
        <div style={{ overflowY: 'auto', maxHeight: 200 }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
            <thead>
              <tr style={{ background: SURFACE }}>
                {['Strike', 'Type', 'Hourly (USDP)', 'Daily (USDP)'].map(h => (
                  <th key={h} style={{
                    padding: '3px 8px', textAlign: 'right', fontSize: 9,
                    color: GRAY, letterSpacing: '0.06em', fontWeight: 700,
                    borderBottom: `1px solid ${LINE}`,
                  }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rates.map((r, i) => {
                const color = r.hourly_rate >= 0 ? GREEN : RED;
                return (
                  <tr key={`${r.strike}-${r.option_type}`} style={{
                    background: i % 2 === 0 ? BG : SURFACE,
                    borderBottom: `1px solid ${LINE}`,
                  }}>
                    <td style={{ padding: '3px 8px', textAlign: 'right', color: WHITE, fontWeight: 600 }}>
                      {r.strike.toLocaleString()}
                    </td>
                    <td style={{ padding: '3px 8px', textAlign: 'right', color: ACCENT, fontSize: 10 }}>
                      {r.option_type.toUpperCase()}
                    </td>
                    <td style={{ padding: '3px 8px', textAlign: 'right', color, fontWeight: 600 }}>
                      {fmtPrice(r.hourly_rate, 4)}
                    </td>
                    <td style={{ padding: '3px 8px', textAlign: 'right', color: GRAY }}>
                      {fmtPrice(r.daily_rate, 4)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
