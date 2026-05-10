# Rust Math Kernel — Rollout Runbook

Phase 1 of the Rust kernel migration. See:
- Spec: [docs/superpowers/specs/2026-05-10-rust-pricing-kernel-design.md](superpowers/specs/2026-05-10-rust-pricing-kernel-design.md)
- Plan: [docs/superpowers/plans/2026-05-10-rust-pricing-kernel.md](superpowers/plans/2026-05-10-rust-pricing-kernel.md)

## Stages

### 1. Build verified, flag off (current)

`PERENNIA_USE_RUST_MATH` unset everywhere. Wheel builds clean in CI. Property
tests pass.

### 2. Staging shadow (48 h)

Set `PERENNIA_USE_RUST_MATH=1` and `PERENNIA_QUOTE_SHADOW=1` on staging.
Both impls run; disagreements log at WARN. Acceptance: zero `shadow_disagreement`
log entries over 48 h of normal traffic.

Rollback: unset env vars, restart.

### 3. Staging canary (1 week)

Set `PERENNIA_USE_RUST_MATH=1`, leave `PERENNIA_QUOTE_SHADOW` off. Acceptance:
no exception spikes; `/health` shows `"kernel": "rust"`; quote latency
histogram shifts left as expected.

Rollback: unset `PERENNIA_USE_RUST_MATH`, restart.

### 4. Mainnet 5% canary (48 h)

Mainnet hosts split: 5% with the flag on, 95% with it off. (Mechanism: per-host
env var, not per-request.) Acceptance: no error rate divergence between cohorts.

### 5. Mainnet 100% (1 release cycle)

Flag on everywhere. Python path retained for emergency rollback.

### 6. Cleanup

Remove `PERENNIA_USE_RUST_MATH` env var support; mark `core/black_scholes.py`,
`core/everlasting.py`, `core/margin.py` Python paths as `# REFERENCE ONLY`
(retained for reference tests).

## Emergency rollback

In any stage: unset `PERENNIA_USE_RUST_MATH` and restart the service. The
Python path is functionally identical and is the source of truth for
numerical correctness.

## Monitoring

- `/health` reports `kernel` field (rust / python) and `kernel_version`.
- Prometheus: scrape per-quote latency histogram (existing). Compare p99 before
  and after flag flip.
- Logs: filter for `"perennia_math: rust kernel active"` startup line.
