# Core DST Principles & Red Lines

## 1. Zero-Intrusion Workspace Discipline
- Never drop temporary plans, `.dst.json` configs, or triage dumps into a target repository.
- Keep intermediate artifacts (`dst-blueprint.md`, `triage-packet.md`, double-run reports) strictly inside `$TMPDIR`.
- The only files committed to a target repository are real production seam refactors, the simulation harness itself, and the permanent regression corpus (e.g. `corpus/regressions.txt`).

## 2. The 6 Mandatory OS-Boundary Seams
1. **Clock**: Instance-scoped virtual clock with support for per-node skew, NTP backward jumps, and drift. Zero stray `now()` / `sleep()` in simulated core logic.
2. **Entropy & IDs**: Instance-scoped deterministic `IdGen` / seeded PRNG (including cryptographic/vault nonces in simulation mode). Avoid nondeterministic hash-map iteration order in serialized output or scheduling decisions.
3. **Fail-Closed Subprocess / External Exec**: Every external CLI or child process routes through an injected `CommandRunner`. Any unmodeled command fails closed and increments a `never!` negative coverage counter.
4. **Network & Stream Faults**: In-process virtual network supporting partitions, one-way drops, latency, byte chunking, RST/EOF, and bidirectional half-open blackholes exceeding keepalive timeouts.
5. **Storage Faults & Durability**: Injectable `BUSY` / `IOERR` faults on real embedded/local storage (e.g. SQLite) plus optional full-fsync mode on a slice of chaos seeds.
6. **Per-Instance Dual-Write Failpoints**: Scoped per simulated server/client instance (NEVER process-global mutable statics) to crash right between an external side effect (API call, subprocess, git push, file write) and local DB commit.

## 3. Universal Invariant Oracle (Always-On)
Never settle for "the simulation did not panic". Check cross-cutting invariants after every step AND after unassisted natural quiescence (`quiesce_natural`):
- **Monotonicity & Read-Your-Writes (RYW)**: Acknowledged revisions and client views never regress backward or drop committed records.
- **At-Most-Once Idempotency**: Retried mutating requests (`request_key` / idempotency key) across lock faults, partitions, and crashes produce `<= 1` side effect always and `== 1` once acknowledged.
- **Liveness & Convergence**: After faults heal, clients and servers converge naturally with zero stuck `InFlight` / `starting` / `delivering` rows and zero background retry storms on terminal auth failures (`AuthFailed` -> 0 dials).
- **Storage & Security Hygiene**: Foreign-key and integrity checks on every database; zero plaintext secrets leaked into snapshots, logs, or outbox files.
- **Shadow Projection Oracles**: Where UI/query read-models couple to backend snapshots, drive the real projection functions inside the oracle without touching native rendering.

## 4. Honesty & Anti-Theater Gates
- **Same-seed determinism**: Running the same seed twice MUST produce byte-identical canonical state digests.
- **Armed-vs-Fired**: Any fault or failpoint with `armed > 0 && fired == 0` fails verification.
- **`never!` negative gate**: Escaped OS subprocesses or blocked seams must stay `== 0`.
- **Sabotage proof**: Intentionally breaking a real production invariant MUST cause DST to fail.

## 5. Clean Testing Boundaries
Keep DST focused on stateful, concurrent, distributed, crash-recovery, and protocol-coupled logic. Do NOT force pure parsers, codec unit tests, or native OS GUI rendering into the simulation harness.
