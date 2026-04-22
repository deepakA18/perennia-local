import { useState, useEffect, useCallback } from 'react';
import { createSolanaRpc, address } from '@solana/kit';
import { resolveAbsoluteUrl } from '../lib/api';

// SPL Token Program
const TOKEN_PROGRAM = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA';

const RPC_PROXY = resolveAbsoluteUrl('/api/rpc');

/**
 * Fetches all SPL token balances for a Solana wallet and returns the
 * largest non-zero balance — which will be the Pacifica USDP (28,900+)
 * rather than small USDC dust.
 *
 * Also exposes the mint address so the caller knows which token was found.
 */
export function useWalletBalance(walletAddress: string | null) {
  const [balance, setBalance] = useState<number | null>(null);
  const [mint, setMint] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    if (!walletAddress) {
      setBalance(null);
      setMint(null);
      return;
    }
    setLoading(true);
    try {
      const rpc = createSolanaRpc(RPC_PROXY);

      // Get ALL SPL token accounts for this wallet
      const result = await rpc.getTokenAccountsByOwner(
        address(walletAddress),
        { programId: address(TOKEN_PROGRAM) },
        { encoding: 'jsonParsed' },
      ).send();

      // Collect all non-zero balances
      const tokens: { mint: string; uiAmount: number }[] = [];
      for (const acc of result.value) {
        const info = (acc.account.data as any)?.parsed?.info;
        if (!info) continue;
        const uiAmount = Number(info.tokenAmount?.uiAmount ?? 0);
        if (uiAmount > 0) {
          tokens.push({ mint: info.mint as string, uiAmount });
        }
      }

      if (tokens.length === 0) {
        setBalance(0);
        setMint(null);
        return;
      }

      // Take the token with the largest balance — Pacifica USDP (28k+) wins over USDC (20)
      const largest = tokens.reduce((a, b) => a.uiAmount > b.uiAmount ? a : b);
      setBalance(largest.uiAmount);
      setMint(largest.mint);
    } catch (e) {
      console.warn('Failed to fetch wallet token balance:', e);
      setBalance(null);
      setMint(null);
    } finally {
      setLoading(false);
    }
  }, [walletAddress]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return { balance, mint, loading, refresh };
}
