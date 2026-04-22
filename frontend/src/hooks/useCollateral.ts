import { useState, useCallback } from 'react';
import type { CollateralBalance } from '../lib/types';
import { fetchJSON } from '../lib/api';

const API = '/api';

export function useCollateral() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getBalance = useCallback(async (user: string) => {
    setLoading(true); setError(null);
    try {
      return await fetchJSON<CollateralBalance>(`${API}/collateral/balance/${encodeURIComponent(user)}`);
    } catch (e: any) { setError(e.message); return null; }
    finally { setLoading(false); }
  }, []);

  return { getBalance, loading, error };
}
