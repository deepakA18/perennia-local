# Strike Count Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reduce the option chain's strike-count selector from `[10, 15, 20, 30, 40, 'All']` to `[10, 20, 40]` and tighten the type by removing the `'All'` branch end-to-end.

**Architecture:** Single coordinated frontend change across three files. The `'All'` removal is type-driven: tightening `ChainStrikeCount` from `number | 'All'` to `number` causes the TypeScript compiler to surface every dead branch that needs deletion. All edits must land in one commit because the type and its consumers are mutually dependent.

**Tech Stack:** TypeScript, React 18, Vite, Bun. No frontend test framework — verification is `bun run build` (runs `tsc && vite build`) plus a dev-server smoke test.

**Spec:** [docs/superpowers/specs/2026-05-03-strike-count-cleanup-design.md](../specs/2026-05-03-strike-count-cleanup-design.md)

---

## Task 1: Tighten type, prune `'All'` branches, update default

**Files:**
- Modify: `frontend/src/components/OptionChainPanel.tsx` (lines 29, 32, 237, 439)
- Modify: `frontend/src/App.tsx` (line 403)
- Modify: `frontend/src/hooks/useOptions.ts` (lines 20, 29)

All edits land together because the type change cascades through every consumer.

- [ ] **Step 1: Edit `OptionChainPanel.tsx` — tighten type and reduce options**

In [frontend/src/components/OptionChainPanel.tsx](../../frontend/src/components/OptionChainPanel.tsx), change line 29:

```ts
// Before:
export type ChainStrikeCount = number | 'All';

// After:
export type ChainStrikeCount = number;
```

Change line 32:

```ts
// Before:
const STRIKE_COUNTS: ChainStrikeCount[] = [10, 15, 20, 30, 40, 'All'];

// After:
const STRIKE_COUNTS: ChainStrikeCount[] = [10, 20, 40];
```

- [ ] **Step 2: Edit `OptionChainPanel.tsx` — remove `'All'` branch in `filteredStrikes`**

Around line 236-243, the `filteredStrikes` memo currently has an `'All'` shortcut:

```ts
// Before:
const filteredStrikes = useMemo(() => {
    if (strikeCount === 'All') return strikes;
    if (strikes.length <= strikeCount) return strikes;
    const atmIdx = strikes.indexOf(atm);
    const half   = Math.floor(strikeCount / 2);
    const start  = Math.max(0, atmIdx - half);
    return strikes.slice(start, start + strikeCount);
}, [strikes, strikeCount, atm]);

// After:
const filteredStrikes = useMemo(() => {
    if (strikes.length <= strikeCount) return strikes;
    const atmIdx = strikes.indexOf(atm);
    const half   = Math.floor(strikeCount / 2);
    const start  = Math.max(0, atmIdx - half);
    return strikes.slice(start, start + strikeCount);
}, [strikes, strikeCount, atm]);
```

- [ ] **Step 3: Edit `OptionChainPanel.tsx` — simplify dropdown `onChange`**

Around line 437-441, the strike-count `<Select>` casts `'All'` specially:

```tsx
// Before:
<Select
  value={String(strikeCount)}
  onChange={v => onStrikeCountChange(v === 'All' ? 'All' : parseInt(v, 10))}
  options={STRIKE_COUNTS.map(c => ({ value: String(c), label: String(c) }))}
/>

// After:
<Select
  value={String(strikeCount)}
  onChange={v => onStrikeCountChange(parseInt(v, 10))}
  options={STRIKE_COUNTS.map(c => ({ value: String(c), label: String(c) }))}
/>
```

- [ ] **Step 4: Edit `App.tsx` — change default**

In [frontend/src/App.tsx](../../frontend/src/App.tsx) line 403:

```tsx
// Before:
const [chainStrikeCount, setChainStrikeCount] = useState<ChainStrikeCount>(15);

// After:
const [chainStrikeCount, setChainStrikeCount] = useState<ChainStrikeCount>(20);
```

- [ ] **Step 5: Edit `useOptions.ts` — tighten opts type and serialization**

In [frontend/src/hooks/useOptions.ts](../../frontend/src/hooks/useOptions.ts), change line 20:

```ts
// Before:
opts?: { period?: 'EV' | '1D' | '7D' | '30D'; strikeCount?: number | 'All' },

// After:
opts?: { period?: 'EV' | '1D' | '7D' | '30D'; strikeCount?: number },
```

Change line 29:

```ts
// Before:
params.set('strike_count', opts.strikeCount === 'All' ? 'all' : String(opts.strikeCount));

// After:
params.set('strike_count', String(opts.strikeCount));
```

- [ ] **Step 6: Run TypeScript build to confirm no broken references**

Run from the `frontend/` directory:

```bash
cd frontend && bun run build
```

Expected: build succeeds with no TypeScript errors. If the compiler surfaces any other file referencing `'All'` or `ChainStrikeCount` in a way that's now invalid, fix it (the spec accounts only for the three files above; if a fourth surfaces, treat it as a found bug — it was a dead branch elsewhere — and remove the `'All'` reference there too).

- [ ] **Step 7: Smoke test in dev server**

Run from the `frontend/` directory:

```bash
cd frontend && bun run dev
```

In the browser, open the app and the option chain panel. Verify:

1. The `STRIKES` dropdown shows exactly three options: `10`, `20`, `40`.
2. On first load, the selected value is `20` and the chain renders ~20 strikes centered on ATM.
3. Switching to `10` shrinks the visible window; switching to `40` widens it. Each re-fetch keeps ATM centered.
4. There is no `All` option anywhere.

Stop the dev server (Ctrl+C) once verified.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/components/OptionChainPanel.tsx frontend/src/App.tsx frontend/src/hooks/useOptions.ts
git commit -m "frontend: reduce strike-count selector to [10, 20, 40], drop 'All'"
```

---

## Self-review notes

- **Spec coverage:** Each spec section maps to a step in Task 1. `STRIKE_COUNTS` reduction → Step 1. Type tightening → Step 1. `filteredStrikes` `'All'` branch → Step 2. Dropdown `onChange` cast → Step 3. App.tsx default → Step 4. `useOptions.ts` opts type + serialization → Step 5. Verification → Steps 6 and 7.
- **Placeholders:** None — every code block shows the exact before/after.
- **Type consistency:** `ChainStrikeCount = number` is consumed identically in `OptionChainPanel.tsx` (the export site), `App.tsx` (via `useState<ChainStrikeCount>(20)` — `20` is a `number`, type-compatible), and `useOptions.ts` (which uses a structural `number` shape, also compatible).
- **No frontend test framework wired.** TDD is impossible here; verification leans on `tsc` (which the type tightening makes effective — every `'All'` branch left behind would be a compile error) plus a manual smoke test. This trade-off is documented in the spec.
