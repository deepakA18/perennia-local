export function fmtPrice(v: number, d = 2): string {
  if (Math.abs(v) >= 1000) return '$' + v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  if (Math.abs(v) >= 1) return '$' + v.toFixed(d);
  return '$' + v.toFixed(4);
}
export function fmtPct(v: number): string { return (v * 100).toFixed(1) + '%'; }
export function fmtGreek(v: number, d = 4): string { return v.toFixed(d); }
export function fmtPnl(v: number): string { return (v >= 0 ? '+' : '') + fmtPrice(v); }
export function fmtCountdown(s: number): string {
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return m + ':' + sec.toString().padStart(2, '0');
}
export function cn(...c: (string | boolean | undefined)[]): string { return c.filter(Boolean).join(' '); }
