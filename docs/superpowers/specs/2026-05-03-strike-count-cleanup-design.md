# Strike Count Cleanup — Design

**Date:** 2026-05-03
**Status:** Approved (awaiting plan)

## Problem

The option chain's strike-count selector at [frontend/src/components/OptionChainPanel.tsx:32](../../frontend/src/components/OptionChainPanel.tsx#L32) currently exposes six options:

```ts
const STRIKE_COUNTS: ChainStrikeCount[] = [10, 15, 20, 30, 40, 'All'];
```

Two issues:

1. **Performance.** `'All'` defers strike-count selection entirely to the backend, which caps at 81 (`safe_count = min(81, max(5, count))` in [api/routes/options.py:103](../../api/routes/options.py#L103)). Rendering up to 81 strike rows — each with bid/ask/greeks for both calls and puts — is a heavy table the user almost never wants.
2. **UX clutter.** Six options is too many for a tier selector, and several values are near-duplicates: `10` vs `15`, `30` vs `40`. Choices feel arbitrary instead of meaningful.

## Out of scope

- Backend `_build_strikes` changes — it already handles any sensible integer count and the `'all'` query-param branch becomes unreachable but harmless.
- Default-value persistence (localStorage / URL state) — verified `strikeCount` is only used as an API query param in [frontend/src/hooks/useOptions.ts:29](../../frontend/src/hooks/useOptions.ts#L29); no persisted user preference to migrate.
- The `ChainPeriod` selector and other chain controls.

## Solution

### Reduce to three distinct tiers

```ts
const STRIKE_COUNTS: ChainStrikeCount[] = [10, 20, 40];
```

Mental model: **focused / standard / wide**. Each tier is roughly 2× the previous, so each is a genuinely different view rather than a near-duplicate. `40` preserves the wide-strategy use case (Strangle / Condor in `SPREAD_TYPES`) without the unbounded cost of `'All'`.

### Simplify the type

```ts
// Before:
export type ChainStrikeCount = number | 'All';

// After:
export type ChainStrikeCount = number;
```

`'All'` returning later is unlikely and trivial to add back. Keeping the union now leaves dead branches in filter and serialization code that are bug-bait.

### Change default

[frontend/src/App.tsx:403](../../frontend/src/App.tsx#L403) currently defaults to `15`:

```ts
const [chainStrikeCount, setChainStrikeCount] = useState<ChainStrikeCount>(15);
```

Change to `20` (the new "standard" tier). `15` is being removed from the option set, so the default must change anyway.

### File changes

| File | Action |
| --- | --- |
| `frontend/src/components/OptionChainPanel.tsx` | `STRIKE_COUNTS` → `[10, 20, 40]`; `ChainStrikeCount` → `number`; remove `'All'` branch in `filteredStrikes` (line 237); remove `'All'` cast in dropdown `onChange` (line 439). |
| `frontend/src/App.tsx` | Default `chainStrikeCount` `15` → `20` (line 403). |
| `frontend/src/hooks/useOptions.ts` | Tighten `getChain` opts type `strikeCount?: number \| 'All'` → `strikeCount?: number` (line 20); remove `'All'` ternary in `params.set('strike_count', ...)` (line 29) — pass `String(opts.strikeCount)` directly. |

## Verification

- TypeScript compiles cleanly (the `'All'` removal will surface any lingering branch via type errors — that is intended).
- Manual smoke test in dev server: open chain, confirm dropdown shows only `10 / 20 / 40`, default lands on `20`, switching tiers re-fetches and re-centers around ATM.

## Cascade

None expected. The change is UI-only; no runtime data shape changes; the backend is untouched.

## Constraints honored

- Do not commit anything.
- Tight scope: dropdown values, type, default, and the three call sites that branch on `'All'`. Nothing else.
- No backend changes.
