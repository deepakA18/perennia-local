import { useState, useCallback } from 'react';
import type { OrderbookData } from '../lib/types';
import { fetchJSON } from '../lib/api';

const API = '/api';

export function useMarket() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getPrices = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<{ prices: Record<string, number> }>(`${API}/market/prices`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const getOrderbook = useCallback(async (symbol = 'BTC') => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<OrderbookData>(`${API}/market/orderbook?symbol=${symbol}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  return { getPrices, getOrderbook, loading, error };
}
