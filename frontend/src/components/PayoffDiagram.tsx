import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ReferenceLine, ResponsiveContainer } from 'recharts';
import { useTheme } from '../ThemeContext';

interface Props {
  data: { spot: number; pnl: number }[];
  spot: number;
  breakevens?: number[];
  title?: string;
}

export default function PayoffDiagram({ data, spot, breakevens = [], title }: Props) {
  const { t: { BG, BORDER, GRAY, ACCENT, GREEN, HIGHLIGHT, MONO } } = useTheme();
  if (!data || data.length === 0) return null;
  const minPnl = Math.min(...data.map(d => d.pnl));
  const maxPnl = Math.max(...data.map(d => d.pnl));
  const pad    = Math.max(Math.abs(maxPnl - minPnl) * 0.1, 10);

  return (
    <div style={{ background: BG, display: 'flex', flexDirection: 'column', height: '100%' }}>
      {title && (
        <div style={{ fontFamily: MONO, fontSize: 10, color: ACCENT, letterSpacing: '0.18em', padding: '10px 14px 0', flexShrink: 0 }}>
          {title}
        </div>
      )}
      <div style={{ flex: 1, minHeight: 0 }}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 22, right: 24, bottom: 16, left: 16 }}>
          <CartesianGrid strokeDasharray="2 4" stroke="#1e2028" />
          <XAxis
            dataKey="spot" type="number" domain={['dataMin', 'dataMax']}
            tickFormatter={(v: number) => '$' + (v / 1000).toFixed(0) + 'K'}
            stroke="#2a2e38" tick={{ fontSize: 11, fill: GRAY, fontFamily: MONO }}
          />
          <YAxis
            domain={[minPnl - pad, maxPnl + pad]}
            tickFormatter={(v: number) => '$' + v.toFixed(0)}
            stroke="#2a2e38" tick={{ fontSize: 11, fill: GRAY, fontFamily: MONO }}
          />
          <Tooltip
            contentStyle={{ backgroundColor: '#12151c', border: `1px solid #2a2e38`, borderRadius: 0, fontSize: 12, fontFamily: MONO }}
            labelStyle={{ color: GRAY }}
            itemStyle={{ color: GREEN }}
            labelFormatter={(v: number) => 'SPOT: $' + v.toLocaleString()}
            formatter={(v: number) => ['$' + v.toFixed(2), 'P&L']}
          />
          <ReferenceLine y={0} stroke="#2a2e38" strokeDasharray="4 4" />
          <ReferenceLine x={spot} stroke="rgba(0,229,255,0.5)" strokeDasharray="5 5"
            label={{ value: 'LAST', fill: HIGHLIGHT, fontSize: 10, fontFamily: MONO, position: 'top' }} />
          {breakevens.map((be, i) => (
            <ReferenceLine key={i} x={be} stroke="rgba(0,229,255,0.4)" strokeDasharray="3 3" />
          ))}
          <Line type="monotone" dataKey="pnl" stroke={GREEN} strokeWidth={2} dot={false} />
        </LineChart>
      </ResponsiveContainer>
      </div>
    </div>
  );
}
