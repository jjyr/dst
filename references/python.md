# Python DST Reference

## Recommended Stack
- **Async Event Loop / Scheduler**: Drive coroutines on a custom deterministic event-loop clock (or step-driven `asyncio` virtual clock advancing only when all ready tasks are drained) with zero wall-clock `asyncio.sleep` leakage.
- **Seams**:
  - Explicit `Clock` protocol (`now_ms() -> int`, `sleep_ms(ms: int)`) injected into services/clients (avoid global monkeypatching like `freezegun` when running isolated multi-host worlds with per-host clock skew).
  - Explicit `random.Random(seed)` instance per world/node; never call module-level `random.*` or `uuid.uuid4()` in core logic.
  - Fail-closed `CommandRunner` protocol wrapping `subprocess.run`/`Popen`.
  - In-memory transport/HTTP adapter with deterministic packet reordering, drops, partitions, and timeouts.
  - Instance-scoped `Failpoints` object passed via constructor/options (never module `global` flags).
- **Storage**:
  - Real `sqlite3` in isolated temp files (or `:memory:` for pure DB tests) wrapped with injectable `OperationalError("database is locked")` and `IOError` faults plus `PRAGMA foreign_key_check` and `PRAGMA quick_check`.
- **Determinism Hygiene**:
  - Set `PYTHONHASHSEED=0` when comparing runs, and always sort `set` / dict keys before computing state digests (`json.dumps(..., sort_keys=True)`).
