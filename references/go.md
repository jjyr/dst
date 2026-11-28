# Go DST Reference (`testing/synctest` & Injected Seams)

## Recommended Stack
- **Virtual Time & Concurrency**: Go 1.24+ `testing/synctest` (for deterministic bubble scheduling and fake time) paired with an explicit `Clock` interface for wall-clock timestamps, skew, and NTP backward jumps.
- **Seams**:
  - `type Clock interface { Now() time.Time; Sleep(ctx context.Context, d time.Duration) error }`
  - Seeded `*math/rand/v2.Rand` (ChaCha8/PCG) injected per world/node; avoid global `rand.*` and `crypto/rand` in sim mode.
  - `type Runner interface { Run(ctx context.Context, cmd Cmd) (Output, error) }` — fail-closed fake runner in DST.
  - Custom `net.Dialer` / `net.Listener` over in-memory `net.Pipe()` wrapped with a fault-injecting `net.Conn` (chunking, stalls, half-open blackholes, RST/EOF, partitions).
  - Instance-scoped `*Failpoints` struct passed via `ServerOptions` (never package-level `var`).
- **Determinism Hygiene**:
  - Go intentionally randomizes `map` iteration order — ALWAYS sort keys (`slices.Sort(maps.Keys(m))`) before emitting state digests, scheduling queues, or serialized responses.
  - Run `go test -race` separately from deterministic seed-digest checks, as `-race` changes scheduling timing outside `synctest`.
- **CLI & CI Pattern**:
  - Expose a deterministic runner (`go test ./sim/... -run TestDSTCorpus`, `-seed=<N>`, `-ops=<M>`, `-report-json=<path>`).
  - Record failing seeds in `sim/corpus/regressions.txt`.
