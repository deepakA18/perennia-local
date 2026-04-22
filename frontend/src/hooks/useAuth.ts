import { useCallback, useMemo } from 'react';
import { usePrivy } from '@privy-io/react-auth';

const PRIVY_CONFIGURED = !!import.meta.env.VITE_PRIVY_APP_ID;

/**
 * Auth hook — delegates to Privy when VITE_PRIVY_APP_ID is set,
 * otherwise returns a safe no-op so the app renders without a provider.
 */
export const useAuth = PRIVY_CONFIGURED ? usePrivyAuth : useNoAuth;

function usePrivyAuth() {
  const privy = usePrivy();

  /**
   * masterWallet — the external EOA (Phantom / Solflare / etc.)
   * Used for on-chain USDP deposit and withdrawal.
   */
  const masterWallet = useMemo(() => {
    if (!privy.authenticated || !privy.user) return null;
    const externalSol = privy.user.linkedAccounts?.find(
      (a: any) =>
        a.type === 'wallet' &&
        a.chainType === 'solana' &&
        a.walletClientType !== 'privy',
    );
    if (externalSol && 'address' in externalSol) return externalSol.address as string;
    // Fall back to any non-privy wallet
    const anyExternal = privy.user.linkedAccounts?.find(
      (a: any) => a.type === 'wallet' && a.walletClientType !== 'privy',
    );
    if (anyExternal && 'address' in anyExternal) return anyExternal.address as string;
    return null;
  }, [privy.authenticated, privy.user]);

  /** Privy user ID — passed to the backend which manages the server agentWallet. */
  const userId = useMemo(() => {
    if (!privy.authenticated || !privy.user) return null;
    return privy.user.id ?? null;
  }, [privy.authenticated, privy.user]);

  const getAuthToken = useCallback(async () => {
    try {
      return await privy.getAccessToken();
    } catch {
      return null;
    }
  }, [privy]);

  return {
    masterWallet,
    userId,
    authenticated: privy.authenticated as boolean,
    ready: privy.ready as boolean,
    connectWallet: privy.connectWallet as (options?: any) => void,
    login: privy.login as () => void,
    logout: privy.logout as () => Promise<void>,
    getAuthToken,
    isPrivy: true,
  };
}

/** Safe no-op returned when VITE_PRIVY_APP_ID is not set (e.g. local dev without .env). */
function useNoAuth() {
  return {
    masterWallet: null as string | null,
    userId: null as string | null,
    authenticated: false,
    ready: true,
    connectWallet: (_options?: any) => {},
    login: () => {},
    logout: async () => {},
    getAuthToken: async () => null as string | null,
    isPrivy: false,
  };
}
