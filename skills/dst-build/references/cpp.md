# C / C++ DST Reference (Single-Threaded Deterministic Event Loop)

## Recommended Stack
- **Event Loop & Scheduler (FoundationDB Pattern)**: Drive all simulated nodes on a single-threaded priority-queue event loop (`SimEventLoop`) advancing virtual time only when ready callbacks/coroutines drain. Eliminate background `std::thread` / `pthread_create` inside simulated core code.
- **Seams**:
  - `IClock` (`now_ms()`, `schedule_after(delay, cb)`) with per-node clock skew and backward NTP jumps. Ban direct `std::chrono::system_clock::now()`, `steady_clock::now()`, `gettimeofday()`, `clock_gettime()`, and `sleep()`.
  - `IRng` / `IIdGen` backed by seeded `std::mt19937_64` / `xoshiro256**` (zero `std::random_device` or `rand()` in core code).
  - `INetwork` / `IStream` virtual transport over in-memory packet/byte queues supporting partitions, reordering, chunking, RST/EOF, and half-open blackholes exceeding keepalive timeouts.
  - `IProcessRunner` fail-closed seam replacing `system()`, `popen()`, `fork()`/`exec*()`.
  - `IStorage` / VFS fault wrapper injecting `ENOSPC`, `EIO`, `SQLITE_BUSY`, torn writes, and crash/reopen (discarding un-fsynced buffered writes on SIGKILL).
  - Per-instance `Failpoints*` pointer passed through node options (`nullptr` in production -> zero overhead).
- **Determinism Hygiene**:
  - Replace `std::unordered_map` / `std::unordered_set` with `std::map` / `std::set` (or sort keys explicitly) whenever iteration affects serialization, scheduling, or digests.
  - Never hash or sort by raw pointer addresses (`uintptr_t`).
  - Run ASan/UBSan builds alongside a deterministic same-seed digest check (`--seed <N> --report-json <path>`).
- **CLI & CI Pattern**:
  - Build a dedicated `dst_sim` binary (linked against real production libraries) supporting `--seed`, `--ops`, `--scenario`, `--assert-coverage`, `--report-json`, and `corpus/regressions.txt` replay.
