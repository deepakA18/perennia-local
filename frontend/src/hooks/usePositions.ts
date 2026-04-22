import { useState, useCallback } from 'react';
import type { Position, PositionDetail, PortfolioGreeks, HedgeStatus, RiskSummary } from '../lib/types';
import { fetchJSON } from '../lib/api';

const API = '/api';

export function usePositions() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getPositions = useCallback(async (user?: string) => {
    setLoading(true); setError(null);
    try {
      const query = user ? `?user=${encodeURIComponent(user)}` : '';
      const data = await fetchJSON<{ positions: Position[]; count: number }>(`${API}/positions${query}`);
      return data;
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getPositionDetail = useCallback(async (positionId: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<PositionDetail>(`${API}/positions/${positionId}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getPortfolioGreeks = useCallback(async (user?: string, asset?: string) => {
    setLoading(true); setError(null);
    try {
      const params = new URLSearchParams();
      if (user) params.set('user', user);
      if (asset) params.set('asset', asset);
      const query = params.toString() ? `?${params}` : '';
      return await fetchJSON<PortfolioGreeks>(`${API}/portfolio/greeks${query}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getHedgeStatus = useCallback(async (symbol = 'BTC') => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<HedgeStatus>(`${API}/hedge/status?symbol=${symbol}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getRiskSummary = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<RiskSummary>(`${API}/risk/summary`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  return { getPositions, getPositionDetail, getPortfolioGreeks, getHedgeStatus, getRiskSummary, loading, error };
}
