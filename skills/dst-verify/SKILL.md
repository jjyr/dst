---
name: dst-verify
description: Independent multi-agent adversarial audit for Deterministic Simulation Testing (DST). Spawns three dedicated reviewer subagents to deeply audit (1) real production-logic wiring vs simulated theater, (2) fault-injection realism and dual-write placement, and (3) state/oracle invariant depth, backed by mechanical import, determinism, telemetry, and auto-reverted sabotage checks.
---

# DST Verify — Three-Agent Deep Adversarial Audit

Never let the authoring (`dst-build`) agent self-certify. Launch **three fresh, independent adversarial reviewer subagents in parallel**, each owning one deep audit dimension. Any `FAIL` from any reviewer blocks approval.

Read [references/principles.md](references/principles.md) first.

## Parallel Three-Reviewer Fan-Out

### Reviewer 1: Real-Logic Wiring Auditor (防模拟空转)
**Question**: *Does the simulation actually execute real production code end-to-end, or did it build a toy reimplementation / bypass real layers?*

1. Run the mechanical import check:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> imports --sim-dir <sim_dir>
   ```
2. **End-to-end call-graph trace**: Pick 3–5 critical simulation operations (writes, sync/RPC, recovery, delivery) and trace the call chain line-by-line from `sim/` into production code:
   - Verify real production handlers, state machines, storage engine (e.g. real SQLite), and client/wire protocol codecs are exercised.
   - Flag any **bypassed production layer** (e.g., calling an internal helper directly to skip auth/framing/outbox/transaction boundaries, or duplicating domain rules inside `sim/`).
   - Verify fakes exist **strictly** at true OS/external boundaries (clock, network, subprocess, third-party HTTP).
3. **Production Sabotage Probe (Gold Standard)**:
   - Mutate 1–2 lines in **real production code** (never inside `sim/`) to break a real business rule (e.g., bypass a conflict guard or skip a cleanup).
   - Run the mechanical sabotage verifier (asserts DST fails AND unconditionally reverts via `git checkout --`):
     ```sh
     python3 scripts/verify_dst.py --repo <repo> sabotage --sim-dir <sim_dir> --run-cmd "<dst_cmd>"
     ```
   - If DST stays green -> **HARD FAIL (`SIMULATED_THEATER`)**.

---

### Reviewer 2: Fault Injection Depth Auditor (深度审查注入故障)
**Question**: *Are injected faults honest, realistically placed at dangerous crash/concurrency windows, and actually firing under pressure?*

1. Run the mechanical honesty telemetry check against a `$TMPDIR` JSON report:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> telemetry --report-json "$TMPDIR/dst-report.json"
   ```
   - Any vacuous fault (`armed > 0 && fired == 0`) or `never!` violation (`> 0`) is a **HARD FAIL**.
2. **Dual-write placement audit**: Inspect every `Failpoint` site in production code:
   - Confirm each failpoint fires **strictly AFTER the external side effect** (remote API call, subprocess launch, git push, file write) and **strictly BEFORE local DB/state commit** — not trivially before both.
   - Confirm failpoints are **instance-scoped** (zero process-global mutable statics).
3. **Failure-mode realism & pressure audit**:
   - Network: partitions, one-way drops, byte chunking, mid-flight RST/EOF, half-open blackholes exceeding keepalive timeouts, stale reconnect racing fresh re-pair.
   - Storage: real `SQLITE_BUSY` / `SQLITE_IOERR` on write/commit paths, torn client outbox/cache writes, optional full-fsync slice.
   - Clock: per-node skew AND backward NTP jumps.
   - Concurrency pressure: verify faults trigger *during* overlapping writes/restarts/retries (not isolated idle ticks where recovery is trivial).
4. **Historical bug cross-check**: Compare injected faults against the top filtered commits from `scripts/mine_bugfixes.py --limit 100 --diff-top 15` and flag any major historical failure mode still missing a fault seam.

---

### Reviewer 3: State & Oracle Depth Auditor (深度审查状态检查)
**Question**: *Do the state checks catch silent corruption, regressions, and liveness bugs—or do they only assert "didn't panic" / tautologies?*

1. Run the mechanical double-run determinism check:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> determinism --run-cmd "<fixed_seed_cmd_with_{report}>"
   ```
   - Any digest divergence across 2 runs of the same seed is a **HARD FAIL**.
2. **Anti-tautology & cadence audit**: Inspect `InvariantOracle` (or equivalent assertion layer):
   - Confirm invariants run **after every step** AND **after unassisted natural quiescence (`quiesce_natural`)** — not only once at the end after artificial cleanup.
   - Flag tautological checks (comparing fake state against itself, skipping checks on error paths, or silently swallowing mismatches).
3. **Six-dimension state-check completeness**:
   - **Monotonicity & Read-Your-Writes (RYW)**: revisions/cursors/timestamps never regress; acknowledged writes never vanish from client views.
   - **At-Most-Once Idempotency**: retried `request_key` mutations produce `<= 1` effect always and `== 1` once acknowledged.
   - **Cross-Node Convergence & Durability**: after healing, client/server snapshots match; committed entities survive SIGKILL/restart with zero stuck `starting`/`delivering`/`InFlight` rows.
   - **Liveness & Resource Bounds**: no leaked orphan processes/sessions; terminal auth failures (`AuthFailed`) issue **0** background dials; concurrency caps (`max_agents`) never oversubscribe.
   - **Storage Integrity & Secret Hygiene**: DB integrity + foreign-key checks run on every node; recursive scan confirms zero plaintext secret leaks in snapshots/logs/outbox.
   - **Shadow Projection Parity**: backend-coupled UI/read models stay consistent with authoritative server state.
4. **Oracle-Targeted Sabotage Probe**:
   - Mutate 1 line in production code that causes **silent state corruption without panicking** (e.g., allow a stale snapshot overwrite or drop a monotonic timestamp clamp) and run `verify_dst.py sabotage`.
   - Confirm the **Oracle itself catches it** (not an accidental panic).

---

## Final Synthesis (Coordinator)

Merge the 3 independent reviewer reports into one table:

| Audit Dimension | Reviewer Agent | Mechanical Gate | Deep Review Verdict | Blocking Gaps |
| --- | --- | --- | --- | --- |
| 1. Real-Logic Wiring | Reviewer 1 | `imports` + `sabotage` | `PASS` / `FAIL` | ... |
| 2. Fault Injection Depth | Reviewer 2 | `telemetry` | `PASS` / `FAIL` | ... |
| 3. State & Oracle Depth | Reviewer 3 | `determinism` + `sabotage` | `PASS` / `FAIL` | ... |

Final verdict: **APPROVED** (all 3 `PASS` and `git status` clean) or **CHANGES REQUESTED** (route exact blocking gaps back to `dst-build`).
