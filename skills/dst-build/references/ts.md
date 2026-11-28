# TypeScript / JavaScript DST Reference

## Recommended Stack
- **Single-Threaded Advantage**: JS/TS event loops are already single-threaded; determinism hinges on eliminating wall-clock, `Math.random()`, `crypto.randomUUID()`, real timers, and real network/process I/O.
- **Seams**:
  - `Clock` interface (`nowMs()`, `setTimeout()`, `clearTimeout()`) backed by a deterministic priority-queue virtual scheduler (advance time explicitly via `world.advanceMs(dt)` instead of real `setTimeout`).
  - Seeded PRNG (e.g. `mulberry32` or `xoshiro128**`) injected via `Rng` / `IdGen` per world.
  - `Transport` / `FetchFn` seam routing all RPC/HTTP/WebSocket calls through an in-memory fault-injecting bus (latency, drops, reordering, partitions, half-open stalls).
  - `CommandRunner` seam wrapping `child_process` (fail-closed in DST).
  - Instance-scoped `Failpoints` registry (never module-level mutable variables).
- **Storage**:
  - Run real in-memory/temp SQLite (e.g. `better-sqlite3` / `bun:sqlite`) or real storage engine behind a fault-injecting wrapper (`SQLITE_BUSY`, torn write, crash/reopen).
- **Determinism Hygiene**:
  - Watch out for `Date.now()`, `new Date()`, `performance.now()`, `Math.random()`, `crypto.randomUUID()`, `Promise.race` with real I/O, and `JSON.stringify` key order differences.
  - Emit a canonical sorted JSON digest and assert identical SHA-256 across 2 runs of the same seed.
