---
name: dst-build
description: Implement or expand a Deterministic Simulation Testing (DST) harness in four disciplined waves (seams & determinism lock, real-logic scenarios & universal oracle, dual-write failpoints & honest telemetry, swarm chaos & shrinker). Loads only the matching language guide (Rust, Go, TypeScript, or Python).
---

# DST Build — Wave-Based Implementation

Build a real, deterministic, high-signal simulation harness strictly in waves.

Read [references/principles.md](references/principles.md) AND **only the matching language reference**:
- Rust -> [references/rust.md](references/rust.md)
- Go -> [references/go.md](references/go.md)
- TypeScript/JS -> [references/ts.md](references/ts.md)
- Python -> [references/python.md](references/python.md)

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
1. Add per-instance `Failpoints` at every confirmed dual-write crash window (external side effect succeeded -> crash before local DB commit -> restart & verify recovery).
2. Add injectable storage (`BUSY`/`IOERR`), network (partition, one-way drop, half-open blackhole past keepalive), and clock skew/backward-jump faults prioritized from `dst-mine`.
3. Implement **Armed-vs-Fired telemetry** and a **`never!` negative coverage gate** (e.g., `exec.blocked_command == 0`):
   - Any fault with `armed > 0 && fired == 0` MUST fail `--assert-coverage`.
   - Emit a structured `--report-json <path>` summary so `dst-verify` can check it mechanically.

### Wave 4: Swarm Chaos, Deterministic Shrinker & Regression Corpus
1. Add a seed-driven `chaos` workload split into focused **Swarm Sub-Profiles** (so fault combinations are not diluted across one flat mix).
2. Implement a deterministic **Shrinker** (prefix binary search + bounded delta-debugging) that minimizes any failing seed to a 3–10 step op trace.
3. Add a permanent regression corpus (`corpus/regressions.txt`, format `<scenario> <seed> [ops] # note`) and wire fast CI gates (`corpus` + focused suite + fixed-seed chaos batch).

## Handoff

When implementation compiles and passes locally, **do not self-certify**. Hand the exact `--sim-dir` and `--run-cmd` to an independent **`dst-verify`** reviewer subagent.
