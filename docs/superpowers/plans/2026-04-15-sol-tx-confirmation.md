# SOL Transaction Confirmation Robustness — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make SOL transfer confirmation resilient to devnet slowness by using strategy-based confirmation with polling fallback, and show a useful error with explorer link on failure.

**Architecture:** Replace the deprecated `confirmTransaction(signature, commitment)` with the strategy-based `confirmTransaction({ signature, blockhash, lastValidBlockHeight }, commitment)`. On timeout, poll `getSignatureStatuses` before giving up. Keep the loading UI active throughout — only error when the tx is definitively dead. Add `getSignatureStatuses` and `getBlockHeight` to the RPC proxy allowlist.

**Tech Stack:** TypeScript (React hook), Python (FastAPI), `@solana/web3.js` v1.98, `pytest`

---

## File Map

| File | Action | Responsibility |
|------|--------|---------------|
| `api/routes/rpc.py` | Modify (line 18-25) | Add `getSignatureStatuses` and `getBlockHeight` to `ALLOWED_METHODS` |
| `tests/test_rpc_proxy.py` | Modify (line 43-56) | Update `test_all_required_methods_allowed` to include new methods |
| `frontend/src/hooks/useSolanaDeposit.ts` | Modify (lines 183-223) | Strategy-based confirmation + polling fallback in `sendSol` |
| `frontend/src/components/DepositWithdrawDialog.tsx` | Modify (lines 47, 357-359) | Destructure `lastTx`, render explorer link on error |

---

### Task 1: Add new RPC methods to proxy allowlist

**Files:**
- Modify: `api/routes/rpc.py:18-25`
- Modify: `tests/test_rpc_proxy.py:43-56`

- [ ] **Step 1: Update the test to expect the new methods**

In `tests/test_rpc_proxy.py`, update the `required` list in `test_all_required_methods_allowed`:

```python
def test_all_required_methods_allowed(self):
    """Every method the frontend needs must be in the allowlist."""
    required = [
        "getBalance",
        "getTokenAccountsByOwner",
        "getLatestBlockhash",
        "getRecentBlockhash",
        "sendTransaction",
        "confirmTransaction",
        "getSignatureStatuses",
        "getBlockHeight",
    ]
    with patch("api.routes.rpc.forward_rpc", new_callable=AsyncMock) as mock_forward:
        mock_forward.return_value = {"jsonrpc": "2.0", "id": 1, "result": {}}
        for method in required:
            resp = client.post("/api/rpc", json=_rpc_body(method))
            assert resp.status_code == 200, f"{method} should be allowed but got {resp.status_code}"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_rpc_proxy.py::TestRpcProxy::test_all_required_methods_allowed -v`
Expected: FAIL — `getSignatureStatuses should be allowed but got 400`

- [ ] **Step 3: Add methods to the allowlist**

In `api/routes/rpc.py`, update `ALLOWED_METHODS`:

```python
ALLOWED_METHODS = frozenset({
    "getBalance",
    "getTokenAccountsByOwner",
    "getLatestBlockhash",
    "getRecentBlockhash",
    "sendTransaction",
    "confirmTransaction",
    "getSignatureStatuses",
    "getBlockHeight",
})
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `uv run pytest tests/test_rpc_proxy.py -v`
Expected: All 4 tests PASS

- [ ] **Step 5: Commit**

```bash
git add api/routes/rpc.py tests/test_rpc_proxy.py
git commit -m "feat: add getSignatureStatuses and getBlockHeight to RPC proxy allowlist"
```

---

### Task 2: Upgrade `sendSol` to strategy-based confirmation with polling fallback

**Files:**
- Modify: `frontend/src/hooks/useSolanaDeposit.ts:183-223`

- [ ] **Step 1: Update blockhash fetch to capture `lastValidBlockHeight`**

In `useSolanaDeposit.ts`, change line 203 from:

```ts
const { blockhash } = await connection.getLatestBlockhash('confirmed');
```

to:

```ts
const { blockhash, lastValidBlockHeight } = await connection.getLatestBlockhash('confirmed');
```

- [ ] **Step 2: Replace deprecated `confirmTransaction` with strategy-based call**

Replace the entire `sendSol` function (lines 183-223) with:

```ts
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
    try {
      await connection.confirmTransaction(
        { signature, blockhash, lastValidBlockHeight },
        'confirmed',
      );
      setStatus('success');
      return signature;
    } catch {
      // Primary confirmation failed — stay in 'confirming' and poll before giving up
    }

    // Fallback: poll getSignatureStatuses up to 5 times, 3s apart
    const MAX_POLLS = 5;
    const POLL_INTERVAL_MS = 3_000;

    for (let i = 0; i < MAX_POLLS; i++) {
      await new Promise(r => setTimeout(r, POLL_INTERVAL_MS));

      const { value: statuses } = await connection.getSignatureStatuses([signature]);
      const status = statuses?.[0];

      if (status) {
        if (status.err) {
          throw new Error(`Transaction failed on-chain: ${JSON.stringify(status.err)}`);
        }
        if (status.confirmationStatus === 'confirmed' || status.confirmationStatus === 'finalized') {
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
```

Key points:
- `setStatus('confirming')` is set once before the primary attempt and stays active through the entire polling cycle — the user sees "Confirming on-chain..." the whole time.
- The primary `confirmTransaction` catch block does NOT set status to `'error'` — it falls through to the polling loop.
- Only the outer catch (or explicit `throw` in the loop) sets `'error'`.

- [ ] **Step 3: Verify the frontend compiles**

Run: `cd frontend && npm run build` (or `bun run build`)
Expected: Build succeeds with no type errors.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/hooks/useSolanaDeposit.ts
git commit -m "feat: use strategy-based tx confirmation with polling fallback for SOL transfers"
```

---

### Task 3: Show explorer link on transaction error in the Deposit dialog

**Files:**
- Modify: `frontend/src/components/DepositWithdrawDialog.tsx:47,357-359`

- [ ] **Step 1: Destructure `lastTx` from the hook**

On line 47 of `DepositWithdrawDialog.tsx`, add `lastTx` to the destructure:

Change:

```ts
const { deposit: depositOnChain, sendSol, status: txStatus, statusLabel, loading: txLoading, error: txError, reset: resetTx } = useSolanaDeposit();
```

to:

```ts
const { deposit: depositOnChain, sendSol, status: txStatus, statusLabel, loading: txLoading, error: txError, lastTx, reset: resetTx } = useSolanaDeposit();
```

- [ ] **Step 2: Replace the raw error display with a friendly message + explorer link**

Replace the error display block (lines 357-359):

```tsx
{txError && txStatus === 'error' && (
  <div style={{ fontSize: 10, color: RED, wordBreak: 'break-word' }}>{txError}</div>
)}
```

with:

```tsx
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
```

This renders:
- When `lastTx` exists (tx was broadcast): a concise "Transaction failed to confirm." message with a clickable explorer link.
- When `lastTx` is null (error before broadcast — e.g. wallet rejected, blockhash fetch failed): the raw error message as before.

- [ ] **Step 3: Verify the frontend compiles**

Run: `cd frontend && npm run build` (or `bun run build`)
Expected: Build succeeds with no type errors.

- [ ] **Step 4: Manual smoke test**

Start the dev server and test the SOL tab in the Deposit Funds dialog:
1. Open the dialog, switch to the SOL (Gas) tab
2. Enter an amount and click "Fund Agent Wallet"
3. Approve in Phantom
4. Verify the loading state shows "Confirming on-chain..." and stays visible (no premature error flash)
5. If devnet is responsive: confirm it shows success
6. If devnet times out: confirm the polling keeps the loading state, then eventually shows the friendly error with an explorer link

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/DepositWithdrawDialog.tsx
git commit -m "feat: show explorer link instead of raw error on SOL transfer failure"
```
