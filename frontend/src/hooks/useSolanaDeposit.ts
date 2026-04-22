/**
 * useSolanaDeposit — real on-chain deposit and withdrawal via Phantom + platform vault.
 *
 * Deposit flow:
 *   1. POST /collateral/deposit/prepare  → { tx_base64 }
 *   2. Deserialize → Phantom.signAndSendTransaction(tx)
 *   3. POST /collateral/deposit/verify   → credit DB
 *
 * Withdrawal flow:
 *   1. POST /collateral/withdraw  → vault signs on-chain, deducts DB
 */

import { useState, useCallback } from 'react';
import { Connection, PublicKey, SystemProgram, LAMPORTS_PER_SOL, Transaction } from '@solana/web3.js';
import { fetchJSON, resolveAbsoluteUrl } from '../lib/api';

const RPC_PROXY = resolveAbsoluteUrl('/api/rpc');

// Phantom window provider type
interface PhantomProvider {
  isPhantom?: boolean;
  signAndSendTransaction: (tx: Transaction) => Promise<{ signature: string }>;
}

function getPhantom(): PhantomProvider {
  const phantom = (window as any).solana as PhantomProvider | undefined;
  if (!phantom?.isPhantom) {
    throw new Error('Phantom wallet not found — please install the Phantom extension');
  }
  return phantom;
}

interface PrepareResponse {
  user: string;
  amount: number;
  mint: string;
  tx_base64: string;
}

interface VerifyResponse {
  user: string;
  deposited: number;
  mint: string;
  tx_signature: string;
  cashBalance: number;
  equity: number;
  already_processed?: boolean;
}

interface WithdrawResponse {
  user: string;
  withdrawn: number;
  destination: string;
  mint: string;
  tx_signature: string;
  cashBalance: number;
  equity: number;
  withdrawable: number;
}

export interface DepositResult {
  deposited: number;
  cashBalance: number;
  equity: number;
  txSignature: string;
}

export interface WithdrawResult {
  withdrawn: number;
  cashBalance: number;
  equity: number;
  withdrawable: number;
  txSignature: string;
}

export type TxStatus =
  | 'idle'
  | 'preparing'      // building unsigned tx
  | 'awaiting_wallet' // Phantom popup open
  | 'confirming'     // tx sent, waiting for on-chain confirm
  | 'verifying'      // calling backend verify
  | 'success'
  | 'error';

export function useSolanaDeposit() {
  const [status, setStatus] = useState<TxStatus>('idle');
  const [error, setError] = useState<string | null>(null);
  const [lastTx, setLastTx] = useState<string | null>(null);

  const deposit = useCallback(async (
    user: string,
    amount: number,
    mint: string,
    /** The Phantom/master wallet address that holds USDP and will sign the tx */
    walletAddress: string,
    decimals = 6,
  ): Promise<DepositResult> => {
    setError(null);
    setLastTx(null);

    try {
      // Step 1: Ask backend to build the unsigned SPL transfer tx
      setStatus('preparing');
      const prepared = await fetchJSON<PrepareResponse>('/api/collateral/deposit/prepare', {
        method: 'POST',
        body: JSON.stringify({ user, wallet_address: walletAddress, amount, mint, decimals }),
      });

      // Step 2: Deserialize the base64 tx and send to Phantom for signing + broadcast
      setStatus('awaiting_wallet');
      const txBytes = Uint8Array.from(atob(prepared.tx_base64), c => c.charCodeAt(0));
      const tx = Transaction.from(txBytes);

      const phantom = getPhantom();
      const { signature } = await phantom.signAndSendTransaction(tx);
      setLastTx(signature);

      // Step 3: Wait briefly for on-chain confirmation then verify with backend
      setStatus('confirming');
      await new Promise(r => setTimeout(r, 3000)); // wait ~3s for confirmation

      // Step 4: Backend verifies on-chain and credits DB
      setStatus('verifying');
      const verified = await fetchJSON<VerifyResponse>('/api/collateral/deposit/verify', {
        method: 'POST',
        body: JSON.stringify({ user, tx_signature: signature }),
      });

      setStatus('success');
      return {
        deposited: verified.deposited,
        cashBalance: verified.cashBalance,
        equity: verified.equity,
        txSignature: verified.tx_signature,
      };
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      setStatus('error');
      throw e;
    }
  }, []);

  const withdraw = useCallback(async (
    user: string,
    amount: number,
    destinationWallet: string,
    mint: string,
    decimals = 6,
  ): Promise<WithdrawResult> => {
    setError(null);
    setLastTx(null);

    try {
      setStatus('preparing');
      const result = await fetchJSON<WithdrawResponse>('/api/collateral/withdraw', {
        method: 'POST',
        body: JSON.stringify({
          user,
          amount,
          destination_wallet: destinationWallet,
          mint,
          decimals,
        }),
      });
      setLastTx(result.tx_signature);
      setStatus('success');
      return {
        withdrawn: result.withdrawn,
        cashBalance: result.cashBalance,
        equity: result.equity,
        withdrawable: result.withdrawable,
        txSignature: result.tx_signature,
      };
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      setStatus('error');
      throw e;
    }
  }, []);

  const sendSol = useCallback(async (
    fromWallet: string,
    toWallet: string,
    solAmount: number,
  ): Promise<string> => {
    setError(null);
    setLastTx(null);

    try {
      setStatus('preparing');
      const connection = new Connection(RPC_PROXY, 'confirmed');
      const lamports = Math.round(solAmount * LAMPORTS_PER_SOL);

      const tx = new Transaction().add(
        SystemProgram.transfer({
          fromPubkey: new PublicKey(fromWallet),
          toPubkey: new PublicKey(toWallet),
          lamports,
        }),
      );
      const { blockhash, lastValidBlockHeight } = await connection.getLatestBlockhash('confirmed');
      tx.recentBlockhash = blockhash;
      tx.feePayer = new PublicKey(fromWallet);

      setStatus('awaiting_wallet');
      const phantom = getPhantom();
      const { signature } = await phantom.signAndSendTransaction(tx);
      setLastTx(signature);

      setStatus('confirming');

      // Primary: strategy-based confirmation (waits until blockhash expires, ~60-90s on devnet)
      let primaryResult: Awaited<ReturnType<typeof connection.confirmTransaction>> | null = null;
      try {
        primaryResult = await connection.confirmTransaction(
          { signature, blockhash, lastValidBlockHeight },
          'confirmed',
        );
      } catch {
        // Swallow all primary-path errors (blockhash expiry, SDK timeout, network).
        // If the RPC is down, the poll calls below will throw to the outer catch.
      }

      if (primaryResult) {
        if (primaryResult.value.err) {
          throw new Error(
            `Transaction failed on-chain: ${JSON.stringify(primaryResult.value.err)}. ` +
            `Check signature ${signature} on Solana Explorer.`
          );
        }
        setStatus('success');
        return signature;
      }

      // Fallback: poll getSignatureStatuses up to 5 times, 3s apart
      const MAX_POLLS = 5;
      const POLL_INTERVAL_MS = 3_000;

      for (let i = 0; i < MAX_POLLS; i++) {
        await new Promise(r => setTimeout(r, POLL_INTERVAL_MS));

        const { value: statuses } = await connection.getSignatureStatuses([signature]);
        const sigStatus = statuses?.[0];

        if (sigStatus) {
          if (sigStatus.err) {
            throw new Error(
              `Transaction failed on-chain: ${JSON.stringify(sigStatus.err)}. ` +
              `Check signature ${signature} on Solana Explorer.`
            );
          }
          if (sigStatus.confirmationStatus === 'confirmed' || sigStatus.confirmationStatus === 'finalized') {
            setStatus('success');
            return signature;
          }
        }

        // Check if blockhash has expired
        const currentBlockHeight = await connection.getBlockHeight('confirmed');
        if (currentBlockHeight > lastValidBlockHeight) {
          throw new Error(
            'Transaction was not confirmed and the blockhash has expired. ' +
            `Check signature ${signature} on Solana Explorer.`
          );
        }
      }

      // All polls exhausted with no confirmation
      throw new Error(
        'Transaction was sent but could not be confirmed. ' +
        `Check signature ${signature} on Solana Explorer.`
      );
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      setStatus('error');
      throw e;
    }
  }, []);

  const reset = useCallback(() => {
    setStatus('idle');
    setError(null);
    setLastTx(null);
  }, []);

  const statusLabel: Record<TxStatus, string> = {
    idle: '',
    preparing: 'Preparing transaction…',
    awaiting_wallet: 'Approve in Phantom…',
    confirming: 'Confirming on-chain…',
    verifying: 'Verifying deposit…',
    success: 'Done',
    error: 'Failed',
  };

  return {
    deposit,
    withdraw,
    sendSol,
    reset,
    status,
    statusLabel: statusLabel[status],
    loading: status !== 'idle' && status !== 'success' && status !== 'error',
    error,
    lastTx,
  };
}
