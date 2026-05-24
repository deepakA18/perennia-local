import { useState, useCallback } from 'react';
import type {
  OptionQuote,
  OptionsOrder,
  OrderDuration,
  OrderType,
  StrategyAnalysis,
  StrategyLeg,
} from '../lib/types';
import { fetchJSON } from '../lib/api';

const API = '/api';

export function useOptions() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getChain = useCallback(async (
    asset = 'BTC',
    opts?: { period?: 'EV' | '1D' | '7D' | '30D'; strikeCount?: number },
  ) => {
    setLoading(true); setError(null);
    try {
      const params = new URLSearchParams({ asset });
      if (opts?.period) {
        params.set('period', opts.period);
      }
      if (opts?.strikeCount != null) {
        params.set('strike_count', String(opts.strikeCount));
      }
      return await fetchJSON<{ asset: string; spot: number; strikes: number[]; quotes: OptionQuote[] }>(`${API}/options/chain?${params.toString()}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const openPosition = useCallback(async (params: {
    user: string; asset: string; strike: number; option_type: string; is_long: boolean; size: number;
  }) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<any>(`${API}/option/open`, { method: 'POST', body: JSON.stringify(params) });
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const closePosition = useCallback(async (positionId: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<any>(`${API}/option/close`, { method: 'POST', body: JSON.stringify({ position_id: positionId }) });
    } catch (e: any) { setError(e.message); throw e; }
    finally { setLoading(false); }
  }, []);

  const closeAllPositions = useCallback(async (params: {
    user: string;
    position_ids?: string[];
  }) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<{
        results: Array<{ position_id: string; status: 'closed' | 'failed'; reason?: string }>;
        closed_count: number;
        failed_count: number;
      }>(`${API}/option/positions/close-all`, { method: 'POST', body: JSON.stringify(params) });
    } catch (e: any) { setError(e.message); throw e; }
    finally { setLoading(false); }
  }, []);

  const submitOrder = useCallback(async (params: {
    user: string;
    asset: string;
    strike: number;
    option_type: string;
    is_long: boolean;
    size: number;
    order_type: OrderType;
    duration: OrderDuration;
    limit_price?: number;
    stop_price?: number;
  }) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<OptionsOrder>(`${API}/option/order`, { method: 'POST', body: JSON.stringify(params) });
    } catch (e: any) { setError(e.message); throw e; }
    finally { setLoading(false); }
  }, []);

  const precheckBatch = useCallback(async (params: {
    user: string;
    legs: Array<{
      asset: string;
      strike: number;
      option_type: string;
      is_long: boolean;
      size: number;
      order_type: OrderType;
      duration: OrderDuration;
      limit_price?: number;
      stop_price?: number;
    }>;
  }) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<{
        ok: boolean;
        reason: string | null;
        total_margin_required: number;
        free_margin: number;
      }>(`${API}/option/orders/precheck`, { method: 'POST', body: JSON.stringify(params) });
    } catch (e: any) { setError(e.message); throw e; }
    finally { setLoading(false); }
  }, []);

  const submitStrategy = useCallback(async (params: {
    user: string;
    legs: Array<{
      asset: string;
      strike: number;
      option_type: string;
      is_long: boolean;
      size: number;
      order_type: OrderType;
      duration: OrderDuration;
      limit_price?: number;
      stop_price?: number;
    }>;
  }) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<{ orders: OptionsOrder[] }>(`${API}/option/strategy`, {
        method: 'POST', body: JSON.stringify(params),
      });
    } catch (e: any) { setError(e.message); throw e; }
    finally { setLoading(false); }
  }, []);

  const getOrders = useCallback(async (user: string, status?: string) => {
    setLoading(true); setError(null);
    try {
      const params = new URLSearchParams({ user });
      if (status) params.set('status', status);
      return await fetchJSON<{ orders: OptionsOrder[]; count: number }>(`${API}/option/orders?${params.toString()}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const cancelOrder = useCallback(async (orderId: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<OptionsOrder>(`${API}/option/order/${orderId}`, { method: 'DELETE' });
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  const analyzeStrategy = useCallback(async (asset: string, legs: StrategyLeg[]) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<StrategyAnalysis>(`${API}/strategy/analyze`, { method: 'POST', body: JSON.stringify({ asset, legs }) });
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  return {
    getChain,
    openPosition,
    closePosition,
    closeAllPositions,
    submitOrder,
    precheckBatch,
    submitStrategy,
    getOrders,
    cancelOrder,
    analyzeStrategy,
    loading,
    error,
  };
}
