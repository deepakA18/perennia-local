import React, { useState, useEffect, useCallback } from 'react';
import { X, Copy, Check } from 'lucide-react';
import { useCollateral } from '../hooks/useCollateral';
import { useWalletBalance } from '../hooks/useWalletBalance';
import { useSolanaDeposit } from '../hooks/useSolanaDeposit';
import { useSolBalance } from '../hooks/useSolBalance';
import { fmtPrice } from '../lib/format';
import { useTheme } from '../ThemeContext';

/* ── Shared modal backdrop ── */
function Backdrop({ children, onClose }: { children: React.ReactNode; onClose: () => void }) {
  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, zIndex: 9999,
        background: 'rgba(0,0,0,0.6)', backdropFilter: 'blur(4px)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
      }}
    >
      <div onClick={e => e.stopPropagation()}>
        {children}
      </div>
    </div>
  );
}

/* ═══════════════════════════════════════════════════════════
   DepositDialog
   ═══════════════════════════════════════════════════════════ */

interface DepositDialogProps {
  open: boolean;
  onClose: () => void;
  userId: string;
  masterWallet: string;
  agentWallet?: string;
  onSuccess?: () => void;
}

export function DepositDialog({ open, onClose, userId, masterWallet, agentWallet, onSuccess }: DepositDialogProps) {
  const { t: { BG, SURFACE, BORDER, WHITE, GRAY, DIM, ACCENT, GREEN, RED, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';

  const { balance: walletUsdp, mint: usdpMint, loading: walletLoading, refresh: refreshWallet } = useWalletBalance(masterWallet);
  const { balance: walletSol, loading: solLoading, refresh: refreshSol } = useSolBalance(masterWallet);
  const { deposit: depositOnChain, sendSol, status: txStatus, statusLabel, loading: txLoading, error: txError, lastTx, reset: resetTx } = useSolanaDeposit();

  const [tab, setTab] = useState<'usdp' | 'sol'>('usdp');
  const [amount, setAmount] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (open) {
      setAmount('');
      setTab('usdp');
      resetTx();
      refreshWallet();
      refreshSol();
    }
  }, [open, resetTx, refreshWallet, refreshSol]);

  // Reset tx state and amount when switching tabs
  useEffect(() => {
    setAmount('');
    resetTx();
  }, [tab, resetTx]);

  // Auto-close on success after a brief delay (USDP only — SOL doesn't affect collateral balance)
  useEffect(() => {
    if (txStatus === 'success' && tab === 'usdp') {
      const t = setTimeout(() => {
        onSuccess?.();
        onClose();
      }, 1500);
      return () => clearTimeout(t);
    }
  }, [txStatus, tab, onClose, onSuccess]);

  const handleCopyAgentWallet = useCallback(() => {
    if (!agentWallet) return;
    void navigator.clipboard.writeText(agentWallet);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }, [agentWallet]);

  const handleMax = () => {
    if (tab === 'usdp' && walletUsdp != null) setAmount(walletUsdp.toFixed(6));
    if (tab === 'sol' && walletSol != null) {
      // Leave a small buffer for the fee itself
      const max = Math.max(0, walletSol - 0.001);
      setAmount(max.toFixed(6));
    }
  };

  const handleSubmit = async () => {
    if (tab === 'usdp') {
      const val = parseFloat(amount);
      if (isNaN(val) || val < 10) return;
      if (!usdpMint) return;
      resetTx();
      try {
        await depositOnChain(userId, val, usdpMint, masterWallet);
        await refreshWallet();
      } catch { /* error set in hook */ }
    } else {
      const val = parseFloat(amount);
      if (isNaN(val) || val <= 0) return;
      if (!agentWallet) return;
      resetTx();
      try {
        await sendSol(masterWallet, agentWallet, val);
        await refreshSol();
      } catch { /* error set in hook */ }
    }
  };

  if (!open) return null;

  const txStatusColor = txStatus === 'success' ? GREEN
    : txStatus === 'error' ? RED
    : txStatus === 'awaiting_wallet' ? '#a78bfa'
    : ACCENT;

  const isUsdpDisabled = txLoading || !amount || parseFloat(amount) < 10;
  const isSolDisabled = txLoading || !amount || parseFloat(amount) <= 0 || !agentWallet;

  return (
    <Backdrop onClose={onClose}>
      <div style={{
        width: 400, background: BG, border: `1px solid ${LINE}`,
        borderRadius: 8, fontFamily: MONO, overflow: 'hidden',
        boxShadow: '0 20px 60px rgba(0,0,0,0.5)',
      }}>
        {/* Header */}
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '16px 20px', borderBottom: `1px solid ${LINE}`,
        }}>
          <span style={{ fontSize: 16, fontWeight: 700, color: WHITE }}>Deposit Funds</span>
          <button onClick={onClose} style={{
            background: 'transparent', border: 'none', cursor: 'pointer',
            color: GRAY, padding: 0, display: 'flex',
          }}>
            <X size={18} />
          </button>
        </div>

        {/* Tab switcher */}
        <div style={{
          display: 'flex', borderBottom: `1px solid ${LINE}`,
        }}>
          {(['usdp', 'sol'] as const).map(t => (
            <button
              key={t}
              onClick={() => setTab(t)}
              style={{
                flex: 1, padding: '10px 0', fontSize: 12, fontWeight: 700,
                fontFamily: MONO, letterSpacing: '0.06em',
                background: 'transparent', border: 'none', cursor: 'pointer',
                color: tab === t ? WHITE : GRAY,
                borderBottom: tab === t ? `2px solid ${ACCENT}` : '2px solid transparent',
                transition: 'color 0.15s, border-color 0.15s',
              }}
            >
              {t === 'usdp' ? 'USDP' : 'SOL (Gas)'}
            </button>
          ))}
        </div>

        {/* Body */}
        <div style={{ padding: '20px', display: 'flex', flexDirection: 'column', gap: 16 }}>

          {tab === 'usdp' ? (
            <>
              {/* Available balance */}
              <div style={{ fontSize: 12, color: GRAY }}>
                Available Balance:{' '}
                <span style={{ color: WHITE, fontWeight: 600 }}>
                  {walletLoading ? '...' : walletUsdp != null ? `${fmtPrice(walletUsdp)} USDP` : '—'}
                </span>
              </div>

              {/* Info text */}
              <div style={{ fontSize: 10, color: '#d4a017', lineHeight: 1.6, letterSpacing: '0.02em' }}>
                Daily deposit limit is $250,000 (resets at UTC 00:00).<br />
                Minimum deposit amount is $10.
              </div>

              {/* Faucet link */}
              <div style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '8px 12px', borderRadius: 4,
                background: `${ACCENT}0d`, border: `1px solid ${ACCENT}33`,
              }}>
                <span style={{ fontSize: 10, color: GRAY }}>Need testnet USDP?</span>
                <a
                  href="https://test-app.pacifica.fi/faucet"
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{
                    fontSize: 10, fontWeight: 700, fontFamily: MONO,
                    color: ACCENT, textDecoration: 'none', letterSpacing: '0.04em',
                  }}
                  onMouseEnter={e => (e.currentTarget.style.textDecoration = 'underline')}
                  onMouseLeave={e => (e.currentTarget.style.textDecoration = 'none')}
                >
                  Claim Faucet →
                </a>
              </div>

              {/* Amount input */}
              <div style={{ position: 'relative' }}>
                <input
                  type="number"
                  value={amount}
                  onChange={e => { const v = e.target.value; if (v === '' || parseFloat(v) >= 0) setAmount(v); }}
                  min="10"
                  placeholder="Min $10"
                  disabled={txLoading}
                  style={{
                    width: '100%', padding: '12px 110px 12px 14px', fontSize: 14, fontFamily: MONO,
                    background: SURFACE, border: `1px solid ${BORDER}`, borderRadius: 4,
                    color: WHITE, outline: 'none', boxSizing: 'border-box',
                    opacity: txLoading ? 0.5 : 1,
                  }}
                  onFocus={e => e.currentTarget.style.borderColor = ACCENT}
                  onBlur={e => e.currentTarget.style.borderColor = BORDER}
                />
                <div style={{
                  position: 'absolute', right: 14, top: '50%', transform: 'translateY(-50%)',
                  display: 'flex', alignItems: 'center', gap: 8,
                }}>
                  <span style={{ fontSize: 11, color: DIM }}>USDP</span>
                  <button onClick={handleMax} disabled={txLoading} style={{
                    fontFamily: MONO, fontSize: 11, fontWeight: 700, color: ACCENT,
                    background: 'transparent', border: 'none', cursor: 'pointer', padding: 0,
                  }}>Max</button>
                </div>
              </div>
            </>
          ) : (
            <>
              {/* Agent wallet destination */}
              <div style={{ fontSize: 11, color: GRAY }}>
                Agent Wallet (destination)
              </div>
              <div style={{
                display: 'flex', alignItems: 'center', gap: 8,
                background: SURFACE, border: `1px solid ${BORDER}`,
                borderRadius: 4, padding: '8px 12px',
              }}>
                <span style={{
                  flex: 1, fontSize: 10, color: WHITE, wordBreak: 'break-all',
                  letterSpacing: '0.03em',
                }}>
                  {agentWallet ?? '—'}
                </span>
                {agentWallet && (
                  <button
                    onClick={handleCopyAgentWallet}
                    title="Copy address"
                    style={{
                      background: 'transparent', border: 'none', cursor: 'pointer',
                      color: copied ? GREEN : GRAY, padding: 0, flexShrink: 0,
                      display: 'flex', alignItems: 'center',
                    }}
                  >
                    {copied ? <Check size={14} /> : <Copy size={14} />}
                  </button>
                )}
              </div>

              {/* Available SOL balance */}
              <div style={{ fontSize: 12, color: GRAY }}>
                Available Balance:{' '}
                <span style={{ color: WHITE, fontWeight: 600 }}>
                  {solLoading ? '...' : walletSol != null ? `${walletSol.toFixed(4)} SOL` : '—'}
                </span>
              </div>

              {/* Info text */}
              <div style={{ fontSize: 10, color: '#d4a017', lineHeight: 1.6, letterSpacing: '0.02em' }}>
                SOL is used to pay on-chain gas fees for the agent wallet.<br />
                0.01–0.1 SOL is typically sufficient.
              </div>

              {/* Faucet link */}
              <div style={{
                display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                padding: '8px 12px', borderRadius: 4,
                background: `${ACCENT}0d`, border: `1px solid ${ACCENT}33`,
              }}>
                <span style={{ fontSize: 10, color: GRAY }}>Need devnet SOL?</span>
                <a
                  href="https://faucet.solana.com/"
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{
                    fontSize: 10, fontWeight: 700, fontFamily: MONO,
                    color: ACCENT, textDecoration: 'none', letterSpacing: '0.04em',
                  }}
                  onMouseEnter={e => (e.currentTarget.style.textDecoration = 'underline')}
                  onMouseLeave={e => (e.currentTarget.style.textDecoration = 'none')}
                >
                  Claim Faucet →
                </a>
              </div>

              {/* Amount input */}
              <div style={{ position: 'relative' }}>
                <input
                  type="number"
                  value={amount}
                  onChange={e => { const v = e.target.value; if (v === '' || parseFloat(v) >= 0) setAmount(v); }}
                  min="0.001"
                  step="0.01"
                  placeholder="Amount in SOL"
                  disabled={txLoading}
                  style={{
                    width: '100%', padding: '12px 110px 12px 14px', fontSize: 14, fontFamily: MONO,
                    background: SURFACE, border: `1px solid ${BORDER}`, borderRadius: 4,
                    color: WHITE, outline: 'none', boxSizing: 'border-box',
                    opacity: txLoading ? 0.5 : 1,
                  }}
                  onFocus={e => e.currentTarget.style.borderColor = ACCENT}
                  onBlur={e => e.currentTarget.style.borderColor = BORDER}
                />
                <div style={{
                  position: 'absolute', right: 14, top: '50%', transform: 'translateY(-50%)',
                  display: 'flex', alignItems: 'center', gap: 8,
                }}>
                  <span style={{ fontSize: 11, color: DIM }}>SOL</span>
                  <button onClick={handleMax} disabled={txLoading} style={{
                    fontFamily: MONO, fontSize: 11, fontWeight: 700, color: ACCENT,
                    background: 'transparent', border: 'none', cursor: 'pointer', padding: 0,
                  }}>Max</button>
                </div>
              </div>
            </>
          )}

          {/* Tx status */}
          {txStatus !== 'idle' && (
            <div style={{
              padding: '8px 12px', borderRadius: 4,
              background: `${txStatusColor}10`, border: `1px solid ${txStatusColor}33`,
              fontSize: 11, color: txStatusColor, display: 'flex', alignItems: 'center', gap: 6,
            }}>
              {txLoading && <span style={{ animation: 'pulse 1s infinite' }}>⟳</span>}
              {txStatus === 'success' && <span>✓</span>}
              {txStatus === 'error' && <span>✗</span>}
              {statusLabel}
            </div>
          )}

          {txError && txStatus === 'error' && (
            <div style={{ fontSize: 10, color: RED, wordBreak: 'break-word' }}>
              {lastTx ? (
                <>
                  <div>Transaction failed to confirm.</div>
                  <a
                    href={`https://explorer.solana.com/tx/${lastTx}?cluster=devnet`}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ color: ACCENT, textDecoration: 'underline', fontSize: 10 }}
                  >
                    View on Solana Explorer →
                  </a>
                </>
              ) : (
                txError
              )}
            </div>
          )}

          {/* Submit */}
          <button
            onClick={handleSubmit}
            disabled={tab === 'usdp' ? isUsdpDisabled : isSolDisabled}
            style={{
              padding: '12px 0', fontSize: 13, fontWeight: 700, fontFamily: MONO,
              letterSpacing: '0.06em', cursor: txLoading ? 'not-allowed' : 'pointer',
              border: 'none', borderRadius: 4,
              background: ACCENT, color: '#000',
              opacity: (tab === 'usdp' ? isUsdpDisabled : isSolDisabled) ? 0.4 : 1,
              transition: 'opacity 0.15s',
            }}
          >
            {txLoading
              ? 'Processing...'
              : tab === 'usdp' ? 'Confirm Deposit' : 'Fund Agent Wallet'}
          </button>
        </div>
      </div>
    </Backdrop>
  );
}

/* ═══════════════════════════════════════════════════════════
   WithdrawDialog
   ═══════════════════════════════════════════════════════════ */

interface WithdrawDialogProps {
  open: boolean;
  onClose: () => void;
  userId: string;
  masterWallet: string;
  withdrawable: number;
  usdpMint: string | null;
  onSuccess?: () => void;
}

export function WithdrawDialog({ open, onClose, userId, masterWallet, withdrawable, usdpMint, onSuccess }: WithdrawDialogProps) {
  const { t: { BG, SURFACE, BORDER, WHITE, GRAY, DIM, ACCENT, GREEN, RED, MONO }, mode } = useTheme();
  const LINE = mode === 'light' ? '#000' : '#fff';

  const { withdraw: withdrawOnChain, status: txStatus, statusLabel, loading: txLoading, error: txError, lastTx, reset: resetTx } = useSolanaDeposit();

  const [amount, setAmount] = useState('');

  useEffect(() => {
    if (open) {
      setAmount('');
      resetTx();
    }
  }, [open, resetTx]);

  useEffect(() => {
    if (txStatus === 'success') {
      const t = setTimeout(() => {
        onSuccess?.();
        onClose();
      }, 1500);
      return () => clearTimeout(t);
    }
  }, [txStatus, onClose, onSuccess]);

  const handleMax = () => {
    if (withdrawable > 0) setAmount(withdrawable.toFixed(6));
  };

  const handleSubmit = async () => {
    const val = parseFloat(amount);
    if (isNaN(val) || val <= 0) return;
    if (!usdpMint) return;
    resetTx();
    try {
      await withdrawOnChain(userId, val, masterWallet, usdpMint);
    } catch {
      // error is set in useSolanaDeposit
    }
  };

  if (!open) return null;

  const txStatusColor = txStatus === 'success' ? GREEN
    : txStatus === 'error' ? RED
    : txStatus === 'awaiting_wallet' ? '#a78bfa'
    : ACCENT;

  return (
    <Backdrop onClose={onClose}>
      <div style={{
        width: 380, background: BG, border: `1px solid ${LINE}`,
        borderRadius: 8, fontFamily: MONO, overflow: 'hidden',
        boxShadow: '0 20px 60px rgba(0,0,0,0.5)',
      }}>
        {/* Header */}
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '16px 20px', borderBottom: `1px solid ${LINE}`,
        }}>
          <span style={{ fontSize: 16, fontWeight: 700, color: WHITE }}>Withdraw Funds</span>
          <button onClick={onClose} style={{
            background: 'transparent', border: 'none', cursor: 'pointer',
            color: GRAY, padding: 0, display: 'flex',
          }}>
            <X size={18} />
          </button>
        </div>

        {/* Body */}
        <div style={{ padding: '20px', display: 'flex', flexDirection: 'column', gap: 16 }}>
          {/* Available balance */}
          <div style={{ fontSize: 12, color: GRAY }}>
            Available Balance:{' '}
            <span style={{ color: WHITE, fontWeight: 600 }}>
              {fmtPrice(withdrawable)}
            </span>
          </div>

          {/* Info text */}
          <div style={{ fontSize: 10, color: '#d4a017', lineHeight: 1.6, letterSpacing: '0.02em' }}>
            Daily withdrawal limit is $250,000, resets at UTC 00:00.
          </div>

          {/* Amount input */}
          <div style={{ position: 'relative' }}>
            <input
              type="number"
              value={amount}
              onChange={e => { const v = e.target.value; if (v === '' || parseFloat(v) >= 0) setAmount(v); }}
              min="0"
              placeholder="Amount"
              disabled={txLoading}
              style={{
                width: '100%', padding: '12px 110px 12px 14px', fontSize: 14, fontFamily: MONO,
                background: SURFACE, border: `1px solid ${BORDER}`, borderRadius: 4,
                color: WHITE, outline: 'none', boxSizing: 'border-box',
                opacity: txLoading ? 0.5 : 1,
              }}
              onFocus={e => e.currentTarget.style.borderColor = ACCENT}
              onBlur={e => e.currentTarget.style.borderColor = BORDER}
            />
            <div style={{
              position: 'absolute', right: 14, top: '50%', transform: 'translateY(-50%)',
              display: 'flex', alignItems: 'center', gap: 8,
            }}>
              <button
                onClick={handleMax}
                disabled={txLoading}
                style={{
                  fontFamily: MONO, fontSize: 11, fontWeight: 700, color: ACCENT,
                  background: 'transparent', border: 'none', cursor: 'pointer', padding: 0,
                }}
              >
                Max
              </button>
              <span style={{ fontSize: 11, color: DIM }}>USDP</span>
            </div>
          </div>

          {/* Tx status */}
          {txStatus !== 'idle' && (
            <div style={{
              padding: '8px 12px', borderRadius: 4,
              background: `${txStatusColor}10`, border: `1px solid ${txStatusColor}33`,
              fontSize: 11, color: txStatusColor, display: 'flex', alignItems: 'center', gap: 6,
            }}>
              {txLoading && <span style={{ animation: 'pulse 1s infinite' }}>⟳</span>}
              {txStatus === 'success' && <span>✓</span>}
              {txStatus === 'error' && <span>✗</span>}
              {statusLabel}
            </div>
          )}

          {txError && txStatus === 'error' && (
            <div style={{ fontSize: 10, color: RED, wordBreak: 'break-word' }}>
              {lastTx ? (
                <>
                  <div>Transaction failed to confirm.</div>
                  <a
                    href={`https://explorer.solana.com/tx/${lastTx}?cluster=devnet`}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ color: ACCENT, textDecoration: 'underline', fontSize: 10 }}
                  >
                    View on Solana Explorer →
                  </a>
                </>
              ) : (
                txError
              )}
            </div>
          )}

          {/* Submit */}
          <button
            onClick={handleSubmit}
            disabled={txLoading || !amount || parseFloat(amount) <= 0}
            style={{
              padding: '12px 0', fontSize: 13, fontWeight: 700, fontFamily: MONO,
              letterSpacing: '0.06em', cursor: txLoading ? 'not-allowed' : 'pointer',
              border: 'none', borderRadius: 4,
              background: ACCENT, color: '#000',
              opacity: txLoading || !amount || parseFloat(amount) <= 0 ? 0.4 : 1,
              transition: 'opacity 0.15s',
            }}
          >
            {txLoading ? 'Processing...' : 'Confirm Withdraw'}
          </button>
        </div>
      </div>
    </Backdrop>
  );
}
