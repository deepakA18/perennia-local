import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchJSON, getAuthToken } from '../lib/api';

interface RegisterResponse {
  privy_user_id: string;
  master_wallet: string;
  agent_wallet: string;
  agent_wallet_privy_id: string | null;
}

/** Poll for a valid auth token with short intervals before giving up. */
async function waitForAuthToken(
  cancelled: () => boolean,
  maxWaitMs = 5000,
): Promise<string | null> {
  const interval = 200;
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    if (cancelled()) return null;
    const token = await getAuthToken();
    if (token) return token;
    await new Promise(r => setTimeout(r, interval));
  }
  return null;
}

/**
 * Automatically calls POST /api/auth/register once a valid auth token AND
 * masterWallet are both available. Waits for the Privy session to be fully
 * initialized before firing the first request, eliminating spurious 401s.
 */
export function useWalletSetup({
  authenticated,
  masterWallet,
}: {
  authenticated: boolean;
  masterWallet: string | null;
}) {
  const [agentWallet, setAgentWallet] = useState<string | null>(null);
  const [registering, setRegistering] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);

  // Track which wallet address has been successfully registered this session
  const registeredWalletRef = useRef<string | null>(null);
  const cancelRef = useRef(false);

  const register = useCallback(async (wallet: string) => {
    // Wait for Privy to issue a valid JWT before making the request.
    const token = await waitForAuthToken(() => cancelRef.current);
    if (cancelRef.current) return;

    if (!token) {
      setRegistering(false);
      setSetupError('Auth token not available — please try reconnecting.');
      return;
    }

    try {
      const res = await fetchJSON<RegisterResponse>('/api/auth/register', {
        method: 'POST',
        body: JSON.stringify({ master_wallet: wallet }),
      });
      if (!cancelRef.current && res?.agent_wallet) {
        registeredWalletRef.current = wallet;
        setAgentWallet(res.agent_wallet);
        setRegistering(false);
        setSetupError(null);
      }
    } catch (err) {
      if (cancelRef.current) return;
      const msg = err instanceof Error ? err.message : String(err);
      setRegistering(false);
      setSetupError(msg);
      console.error('[useWalletSetup] Registration failed:', msg);
    }
  }, []);

  useEffect(() => {
    if (!authenticated || !masterWallet) {
      // Wallet disconnected or not authenticated — reset everything
      cancelRef.current = true;
      setAgentWallet(null);
      setRegistering(false);
      setSetupError(null);
      registeredWalletRef.current = null;
      return;
    }

    // Already registered this wallet address this session — nothing to do
    if (registeredWalletRef.current === masterWallet) return;

    cancelRef.current = false;
    setRegistering(true);
    setSetupError(null);

    void register(masterWallet);

    return () => {
      cancelRef.current = true;
    };
  }, [authenticated, masterWallet, register]);

  return { agentWallet, registering, setupError };
}
