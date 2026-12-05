---
name: dst-build
description: Implement or expand a Deterministic Simulation Testing (DST) harness in four disciplined waves (seams & determinism lock, real-logic scenarios & universal oracle, dual-write failpoints & honest telemetry, swarm chaos & shrinker), closing coverage_ledger.jsonl seed rows along the way. Loads only the matching language guide when available (Rust, Go, TypeScript, Python, C/C++, JVM, Zig) or falls back to universal principles.
---

# DST Build — Wave-Based Implementation

Build a real, deterministic, high-signal simulation harness strictly in waves.

Read [references/principles.md](references/principles.md) AND **only the matching language reference** (if available):
- Rust -> [references/rust.md](references/rust.md)
- Go -> [references/go.md](references/go.md)
- TypeScript/JS -> [references/ts.md](references/ts.md)
- Python -> [references/python.md](references/python.md)
- C/C++ -> [references/cpp.md](references/cpp.md)
- Java / Kotlin / Scala -> [references/jvm.md](references/jvm.md)
- Zig -> [references/zig.md](references/zig.md)
- Other supported script languages (C#, Swift, Ruby, Elixir, PHP) -> apply the 6 universal seams directly from [references/principles.md](references/principles.md).

## Pre-Build State Check

Resolve external paths and verify whether `blueprint.md` / `exclusions.json` are fresh against current `HEAD`:
```sh
python3 scripts/verify_dst.py --repo <repo> state-paths --mkdir
```
If `blueprint.md` is `stale`, refresh changed core files before coding. If `<persistent_dir>/coverage_ledger.jsonl` exists, track each seed row through Waves 1–4 instead of cherry-picking easy items.

## Four-Wave Implementation Order

Do NOT jump straight to a giant random chaos fuzzer before Waves 1–2 are locked.

### Wave 1: Deterministic Seams & Same-Seed Lock
1. Refactor core stateful modules to accept instance-scoped `Clock`, `IdGen`/seeded RNG, fail-closed `CommandRunner`, and transport/storage seams. Remove process-global mutable statics from core logic.
2. Re-run `scripts/audit_nondeterminism.py --repo <repo> --scope <core_dirs>` until core leaks are eliminated.
3. Wire real production storage/handlers inside a minimal `SimWorld` and add a **`same_seed_produces_identical_digest`** test on Day 1.

### Wave 2: Real-Logic Scenarios & Universal Invariant Oracle
1. Build a single universal `InvariantOracle` run after every step AND after unassisted natural quiescence (`quiesce_natural`):
   - Monotonic revisions/cursors & Read-Your-Writes (RYW)
   - At-Most-Once idempotency across retries and restarts
   - Liveness & convergence (zero stuck in-flight/starting rows, zero background retry storms on terminal errors)
   - Storage integrity (`foreign_key_check`, `quick_check`) & secret hygiene
   - Shadow projection checks for backend-coupled UI/read models when applicable
2. Write focused deterministic scenarios driving **real production handlers/clients** (never reimplement business logic inside `sim/`).

### Wave 3: Mined Faults, Dual-Write Failpoints & Honesty Telemetry
1. Add per-instance `Failpoints` at every confirmed dual-write crash window (external side effect succeeded -> crash before local DB commit -> restart & verify recovery) and cover sibling write endpoints sharing the same boundary.
2. Add injectable storage (`BUSY`/`IOERR`), network (partition, one-way drop, half-open blackhole past keepalive), and clock skew/backward-jump faults prioritized from `dst-mine`.
3. Implement **Armed-vs-Fired telemetry** and a **`never!` negative coverage gate** (e.g., `exec.blocked_command == 0`):
   - Any fault with `armed > 0 && fired == 0` MUST fail `--assert-coverage`.
   - Emit a structured `--report-json <path>` summary so `dst-verify` can check it mechanically.

### Wave 4: Swarm Chaos, Deterministic Shrinker & Regression Corpus
1. Add a seed-driven `chaos` workload split into focused **Swarm Sub-Profiles** (so fault combinations are not diluted across one flat mix):
   - Separate **fixed-config same-seed A/B KPI comparisons** from **Config-Fuzzed Invariant Swarms** (which randomize production config knobs + correlated fault storms and assert only unconditional hard invariants).
   - Emit lifecycle **funnel** counters (`attempted -> admitted -> committed -> terminal` + top reject reasons) in `--report-json` so you verify random seeds actually reach deep execution paths rather than aborting at entry guards.
   - Model realistic external latency, failure rates, and rate-limit queuing (avoid zero-cost mocks), and add deterministic **guaranteed slots** for rare compound fault paths so random Swarm seeds never flake with `armed > 0 && fired == 0`.
2. Implement a deterministic **Shrinker** (prefix binary search + bounded delta-debugging) that minimizes any failing seed to a 3–10 step op trace.
3. Add a permanent regression corpus (`corpus/regressions.txt` or structured JSON for polyglot repos) and wire a **repo-owned DST/Swarm gate script**:
   - Apply **Build-Once & Tiered Instrumentation** principles: pre-build once outside the Swarm loop, bound per-lane concurrency to avoid CPU thrashing, isolate runtime hygiene (clear proxy vars, pin `TZ=UTC` & hash seed, enforce stage timeout, archive failing seed + `repro`), and reserve heavy sanitizers / double-run determinism for PR, round 1, or sampled seeds.
   - Enforce 0 orphan DST tests in the repo's own gate script and verify required-suite & funnel telemetry (`scripts/verify_dst.py telemetry --require-suite ... --require-funnel-nonzero ...`).

## Absorb & Generalize External Bug Feedback

When implementing a `feedback` row from **`dst-feedback`** (see [references/feedback.md](references/feedback.md)):
1. Add the minimal deterministic regression to `corpus/regressions.txt` (with pre-fix reproduction or `sabotage` red-green proof).
2. Wire the generalized `Fault` (including sibling boundaries), `Chaos Op`, and universal `Oracle` directly into the **Wave 4 random-seed Swarm loop** (with a bug-biased Swarm sub-profile/weight), rather than writing an isolated single-fault test or static parameter matrix.
3. Verify the random-seed batch via `verify_dst.py telemetry --report-json <batch> --require-fault <name> --require-oracle <name>` (and `--min-co-occurring` when multiple faults exist).

## Ledger Closure & Handoff

1. Update every row in `<persistent_dir>/coverage_ledger.jsonl` with its explicit closure status:
   - `covered` (with `coverage_ref`: exact `path:line`, failpoint name, or scenario name),
   - `not_applicable` (with concrete source-backed `reason`), or
   - `deferred` (with concrete precondition/scope `reason`).
2. Verify ledger hygiene before handoff:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> ledger --action check
   ```
3. **Do not self-certify**. Hand ONLY the clean repo path, `--sim-dir`, `--build-cmd`, and `--run-cmd` to an independent **`dst-verify`** workflow (no builder rationalizations).
