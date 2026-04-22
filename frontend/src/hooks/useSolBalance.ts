import { useState, useEffect, useCallback } from 'react';
import { resolveAbsoluteUrl } from '../lib/api';

const RPC_PROXY = resolveAbsoluteUrl('/api/rpc');
const LAMPORTS_PER_SOL = 1_000_000_000;

/** Fetches the native SOL balance (in SOL, not lamports) for a wallet. */
export function useSolBalance(walletAddress: string | null) {
  const [balance, setBalance] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    if (!walletAddress) { setBalance(null); return; }
    setLoading(true);
    try {
      const res = await fetch(RPC_PROXY, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          jsonrpc: '2.0', id: 1, method: 'getBalance',
          params: [walletAddress, { commitment: 'confirmed' }],
        }),
      });
      const json = await res.json() as { result?: { value?: number } };
      setBalance((json.result?.value ?? 0) / LAMPORTS_PER_SOL);
    } catch {
      setBalance(null);
    } finally {
      setLoading(false);
    }
  }, [walletAddress]);

  useEffect(() => { void refresh(); }, [refresh]);

  return { balance, loading, refresh };
}
