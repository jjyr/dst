# JVM DST Reference (Java / Kotlin / Scala)

## Recommended Stack
- **Virtual Time & Concurrency**:
  - **Java**: Inject `java.time.Clock` and a deterministic single-threaded `ScheduledExecutorService` / step-driven virtual event loop (never `Executors.new*`, `new Thread()`, `Thread.sleep()`, or `CompletableFuture.supplyAsync()` on common `ForkJoinPool`).
  - **Kotlin**: Inject `Clock` + `CoroutineDispatcher` backed by `TestCoroutineScheduler` (`StandardTestDispatcher`) so all coroutines run deterministically on one thread without `GlobalScope.launch` or `Thread.sleep()`.
  - **Scala**: Inject virtual `Clock` + deterministic single-threaded `ExecutionContext` (ban `ExecutionContext.Implicits.global`).
- **Seams**:
  - Seeded `java.util.Random(seed)` / `SplittableRandom(seed)` / `kotlin.random.Random(seed)` injected per simulated node (zero `UUID.randomUUID()`, `Math.random()`, `ThreadLocalRandom`, or unseeded `new Random()`).
  - Fail-closed `CommandRunner` interface wrapping `ProcessBuilder` / `Runtime.exec()`.
  - In-memory virtual transport (or Netty `EmbeddedChannel` + fault-injecting router) supporting partitions, drops, reordering, byte chunking, RST/EOF, and half-open blackholes.
  - Real embedded storage (SQLite JDBC / H2 / RocksDB / WAL) behind a fault-injecting wrapper (`SQLITE_BUSY`, `IOException`, torn writes, crash/reopen).
  - Per-instance `Failpoints` object passed via constructor/DI (never `static` mutable `ConcurrentHashMap` / `Atomic*`).
- **Determinism Hygiene**:
  - Replace `HashMap` / `HashSet` / `ConcurrentHashMap` with `LinkedHashMap` / `TreeMap` (or explicit key sorting) whenever iteration affects state digests, scheduling, or wire output.
  - Never use `System.identityHashCode()` or `Object.hashCode()` for tie-breaking.
- **CLI & CI Pattern**:
  - Expose a deterministic JUnit/CLI runner (`./gradlew :sim:test -Pdst.seed=42` or dedicated main class) with `--report-json`, `--assert-coverage`, shrinker, and `corpus/regressions.txt`.
