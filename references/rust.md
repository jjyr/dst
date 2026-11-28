# Rust DST Reference (`turmoil` + Tokio)

## Recommended Stack
- **Network & Scheduler**: [`turmoil`](https://github.com/tokio-rs/turmoil) confined strictly to the `sim` crate (`crates/sim`). Zero `turmoil` leakage into production binaries.
- **Runtime**: Run each simulated server/client in its own Turmoil host (`current_thread` Tokio runtime) with inline worker pumping (`inline_workers: true`) so background tasks never race the virtual clock.
- **Seams**:
  - `Arc<dyn Clock>` (backed by `TurmoilClock` with per-host skew/jump).
  - `Arc<dyn IdGen>` (deterministic counter/PRNG; deterministic vault RNG in DST, `OsRng` in prod).
  - `Arc<dyn CommandRunner>` (fail-closed `SimExec` in DST; ban `std::process::Command::new` via `clippy.toml` `disallowed-methods`).
  - `Option<Arc<Failpoints>>` per server/client instance (`None` in production -> zero overhead).
  - `StorageFaultInjector` wrapping SQLite transactions (`SQLITE_BUSY`, `SQLITE_IOERR`) + `PRAGMA foreign_key_check` / `PRAGMA quick_check`.
- **Determinism Hygiene**:
  - Replace `HashMap` iteration affecting ordering/digests with `BTreeMap` or explicit sort keys.
  - Eliminate cold-start OS probes in `SimWorld`.
  - Keep a `determinism_same_seed_produces_identical_digest` guard from Wave 1.
- **CLI & CI Pattern**:
  - `sim run --seeds 1 --assert-coverage --seed-timeout 60` (Gate A: focused scenarios)
  - `sim random --scenario chaos --seeds 12 --jobs 4 --master-seed 2026 --assert-coverage` (Gate B: Swarm chaos)
  - `sim corpus --jobs 4 --seed-timeout 60` (permanent `corpus/regressions.txt` replay)
  - `sim shrink --seed <N> --ops <M>` (prefix binary search + delta-debugging minimizer)
