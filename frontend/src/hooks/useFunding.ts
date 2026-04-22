import { useState, useEffect, useCallback } from 'react';
import type { FundingRate, FundingProjection, FundingHistory } from '../lib/types';
import { fetchJSON } from '../lib/api';

const API = '/api';

/**
 * Countdown timer synced from WS broadcast.
 * Rule 1: Reset state during render when prop changes instead of
 * syncing via useEffect(() => setState(prop), [prop]).
 */
export function useFundingCountdown(initialSeconds: number) {
  const [seconds, setSeconds] = useState(initialSeconds);
  const [prev, setPrev] = useState(initialSeconds);
  if (initialSeconds !== prev) {
    setPrev(initialSeconds);
    setSeconds(initialSeconds);
  }

  useEffect(() => {
    if (seconds <= 0) return;
    const timer = setInterval(() => { setSeconds(s => Math.max(0, s - 1)); }, 1000);
    return () => clearInterval(timer);
  }, [seconds > 0]);

  return seconds;
}

/** REST-based funding data fetchers. */
export function useFundingData() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getFundingRates = useCallback(async (asset = 'BTC') => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<{ asset: string; spot: number | null; next_settlement_in: number; rates: FundingRate[] }>(
        `${API}/funding/current?asset=${asset}`,
      );
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getProjectedFunding = useCallback(async (positionId: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<FundingProjection>(`${API}/funding/projected/${positionId}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getFundingHistory = useCallback(async (positionId: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<FundingHistory>(`${API}/funding/history/${positionId}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  return { getFundingRates, getProjectedFunding, getFundingHistory, loading, error };
}
