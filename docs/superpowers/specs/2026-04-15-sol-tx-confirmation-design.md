# SOL Transaction Confirmation Robustness

**Date:** 2026-04-15
**Status:** Approved
**Scope:** Devnet-only SOL transfer confirmation in the Deposit Funds dialog

## Problem

When funding an agent wallet with SOL via the Deposit Funds dialog, the transaction frequently times out with:

> "Transaction was not confirmed in 30.00 seconds. It is unknown if it succeeded or failed."

This happens because:

1. The `sendSol` function in `useSolanaDeposit.ts` uses the **deprecated** single-argument `confirmTransaction(signature, 'confirmed')` which has a hard 30-second timeout.
2. Devnet is routinely slower than 30 seconds for confirmation.
3. The transaction often _did_ land on-chain, but the user sees a failure with no way to verify.
4. The error message dumps the raw error string with no explorer link.

## Approach

**Strategy-based confirmation + manual polling fallback + better error UX** (Approach B from brainstorming).

- Fix the confirmation API to use the modern strategy-based call.
- If the primary confirmation times out, poll `getSignatureStatuses` before giving up.
- Never re-send the transaction (avoids double-send risk).
- Keep the loading/confirming UI active throughout polling — never flash an error for a timeout alone.
- Only show an error when the transaction is definitively dead (blockhash expired or on-chain failure).
- On final failure, show a friendlier error with a Solana Explorer link.

## Design

### 1. `sendSol` confirmation logic (`frontend/src/hooks/useSolanaDeposit.ts`)

**Blockhash fetch** — capture `lastValidBlockHeight` alongside `blockhash`:

```ts
const { blockhash, lastValidBlockHeight } = await connection.getLatestBlockhash('confirmed');
```

**Primary confirmation** — replace deprecated call with strategy-based:

```ts
await connection.confirmTransaction(
  { signature, blockhash, lastValidBlockHeight },
  'confirmed'
);
```

This waits until the blockhash expires (~60-90s on devnet) rather than a flat 30s timeout.

**Fallback polling** — if the primary confirmation throws, stay in `'confirming'` status (keep loading UI) and poll before giving up. The user should see "Confirming on-chain..." the entire time — no error flash for a timeout.

```
Catch primary confirmation error (do NOT set status to 'error'):
  Poll getSignatureStatuses up to 5 times, 3 seconds apart:
    - If status shows 'confirmed' or 'finalized' -> treat as success
    - If status shows an error (tx failed on-chain) -> fail immediately
    - Check getBlockHeight vs lastValidBlockHeight on each poll
    - If blockHeight > lastValidBlockHeight -> blockhash expired, give up
    - If all 5 polls return null -> give up
```

**Error shaping** — only set `status` to `'error'` when the transaction is definitively dead:
- Blockhash expired (`blockHeight > lastValidBlockHeight`)
- On-chain error in signature status
- All polling attempts exhausted with no status

On failure, throw an error that includes the signature so the UI can render an explorer link. The error message should be concise (not the raw web3.js dump).

### 2. RPC proxy allowlist (`api/routes/rpc.py`)

Add two methods required by the polling fallback:

```python
ALLOWED_METHODS = frozenset({
    "getBalance",
    "getTokenAccountsByOwner",
    "getLatestBlockhash",
    "getRecentBlockhash",
    "sendTransaction",
    "confirmTransaction",
    "getSignatureStatuses",  # new - for tx confirmation polling
    "getBlockHeight",        # new - for blockhash expiry check
})
```

No other backend changes needed.

### 3. Error display (`frontend/src/components/DepositWithdrawDialog.tsx`)

**Key UX principle:** The loading UI ("Confirming on-chain...") stays active throughout the entire confirmation + polling cycle. The user only sees an error when the transaction is definitively dead.

When the SOL tab shows a transaction error and `lastTx` is available:

- Show a concise message: "Transaction failed to confirm."
- Render a clickable link: "View on Solana Explorer" pointing to `https://explorer.solana.com/tx/{lastTx}?cluster=devnet`
- The friendly message + explorer link only renders when `lastTx` is set (meaning the tx was actually broadcast). If the error occurs before sending (blockhash fetch failure, wallet rejected before broadcast, etc.), show the raw error as-is.

The hook already exposes `lastTx`. The dialog needs to destructure it in the deposit/SOL flow (currently only used in the withdraw flow).

## Files Changed

| File | Change |
|------|--------|
| `frontend/src/hooks/useSolanaDeposit.ts` | Strategy-based confirmation + polling fallback in `sendSol` |
| `api/routes/rpc.py` | Add `getSignatureStatuses` and `getBlockHeight` to allowlist |
| `frontend/src/components/DepositWithdrawDialog.tsx` | Friendlier timeout error with Solana Explorer link |

## Files Not Changed

- `deposit` (USDP) flow — uses backend verify endpoint, different confirmation pattern
- `withdraw` flow — backend-initiated via Privy, not affected
- No new dependencies, no new files

## Confirmation Flow Diagram

```
Build tx -> Fetch blockhash + lastValidBlockHeight
         -> Phantom signs & sends
         -> status = 'confirming' (loading UI shown from here until resolution)
         -> Primary: confirmTransaction (strategy-based, ~60-90s)
            |
            +-- Success -> status = 'success'
            |
            +-- Timeout -> (stay in 'confirming', NO error flash)
                           |
                           Fallback polling loop (up to 5x, 3s apart):
                           |
                           +-- getSignatureStatuses
                           |     +-- confirmed/finalized -> status = 'success'
                           |     +-- on-chain error      -> status = 'error' + explorer link
                           |     +-- null                -> continue polling
                           |
                           +-- getBlockHeight > lastValidBlockHeight
                           |     -> status = 'error' (blockhash expired) + explorer link
                           |
                           +-- All polls exhausted
                                 -> status = 'error' + explorer link
```
