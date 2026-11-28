# Zig DST Reference (TigerBeetle-Style Explicit IO & PRNG)

## Recommended Stack
- **Architecture (Explicit Capabilities, Zero Hidden OS Calls)**:
  - Model every stateful replica/client as a deterministic state machine parameterized by comptime or vtable interfaces (`Time`, `IO` / `Storage`, `MessageBus`, `std.Random`) stepped by a single-threaded `Simulator` tick loop.
  - Zero `std.Thread.spawn`, zero `std.Thread.sleep`, zero `std.crypto.random`, and zero `std.time.*` calls inside simulated core modules.
- **Seams**:
  - `Time` interface (`monotonic()`, `realtime()`) with per-replica clock offset, drift, and backward NTP jumps.
  - Seeded `std.Random.DefaultPrng.init(seed)` passed explicitly into every replica and fault generator (never global RNG).
  - Simulated `Storage` implementing the exact async read/write/fsync completion interface as production `IO`, supporting read/write faults, misdirected/torn writes, and crash-recovery (losing un-fsynced sectors).
  - Simulated `MessageBus` with configurable packet drop, duplication, reordering, asymmetric partitions, and path latency.
  - Fail-closed `CommandRunner` if core logic invokes `std.process.Child`.
  - Per-replica `Failpoints` struct fields (never file-scope mutable `var`).
- **Determinism Hygiene**:
  - Keep deterministic iteration order when hashing state (`std.AutoArrayHashMap` or explicit sort before computing canonical state hashes).
  - Use `std.testing.allocator` / fixed-capacity arena pools to detect memory leaks alongside state-invariant checks.
- **CLI & CI Pattern**:
  - Build a dedicated `zig build vopr` / `zig build sim` simulator binary taking `--seed=<u64>`, `--ticks=<N>`, `--report-json=<path>`, `--assert-coverage`, and replaying `corpus/regressions.txt`.
