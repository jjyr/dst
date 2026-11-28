---
name: dst-verify
description: Independent multi-agent adversarial audit for Deterministic Simulation Testing (DST). Spawns three zero-bias reviewer subagents to deeply audit (1) real production-logic wiring vs simulated theater, (2) fault-injection realism, dual-write placement, and sibling operations, and (3) state/oracle invariant depth, with optional multi-pass deepening and strict executed-vs-static proof contracts.
---

# DST Verify — Three-Agent Deep Adversarial Audit

Never let the authoring (`dst-build`) agent self-certify. Launch **three fresh, zero-bias reviewer subagents in parallel**, each owning one deep audit dimension. Any `FAIL` from any reviewer blocks approval.

Read [references/principles.md](references/principles.md) first.

## Zero-Bias Isolation Rule (Mandatory)

When spawning Reviewer 1, Reviewer 2, and Reviewer 3:
- Start each reviewer **fresh** (no inherited builder turn history).
- **Keep parent hypotheses, builder justifications, and "I already tested X" claims OUT of each assignment.** Pass ONLY `<repo>`, `<sim_dir>`, `<run_cmd>`, and external `<persistent_dir>/exclusions.json` (if present, read as evidence that must still hold against current source).
- Each reviewer must inspect source and run commands independently, and **distinguish `executed` proof from `static-only` conclusions**. A `static-only` review can NEVER produce `APPROVED`.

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
3. **Production Sabotage Probe (Gold Standard — Executed Proof)**:
   - Mutate 1–2 lines in **real production code** (never inside `sim/`) to break a real business rule (e.g., bypass a conflict guard or skip a cleanup).
   - Run the mechanical sabotage verifier (asserts DST fails AND unconditionally reverts via `git checkout --`):
     ```sh
     python3 scripts/verify_dst.py --repo <repo> sabotage --sim-dir <sim_dir> --run-cmd "<dst_cmd>"
     ```
   - If DST stays green -> **HARD FAIL (`SIMULATED_THEATER`)**.

---

### Reviewer 2: Fault Injection Depth Auditor (深度审查注入故障)
**Question**: *Are injected faults honest, realistically placed at dangerous crash/concurrency windows, covering sibling endpoints, and firing under pressure?*

1. Run the mechanical honesty telemetry check against a `$TMPDIR` JSON report:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> telemetry --report-json "<temporary_dir>/dst-report.json"
   ```
   - Any vacuous fault (`armed > 0 && fired == 0`) or `never!` violation (`> 0`) is a **HARD FAIL**.
2. **Dual-write placement & sibling operation audit**:
   - Inspect every `Failpoint` site in production code: confirm each fires **strictly AFTER the external side effect** (remote API call, subprocess launch, git push, file write) and **strictly BEFORE local DB/state commit**, and is **instance-scoped** (zero global mutable statics).
   - **Sibling check**: for every write/external boundary guarded by a failpoint or storage fault, inspect sibling operations sharing that same boundary (e.g. `create` vs `update` vs `delete` vs `retry`) and flag unprotected siblings.
3. **Failure-mode realism & concurrency pressure**:
   - Network: partitions, one-way drops, byte chunking, mid-flight RST/EOF, half-open blackholes exceeding keepalive timeouts, stale reconnect racing fresh re-pair.
   - Storage: real `SQLITE_BUSY` / `SQLITE_IOERR` on write/commit paths, torn client outbox/cache writes, optional full-fsync slice.
   - Clock: per-node skew AND backward NTP jumps.
   - Confirm faults trigger *during* overlapping writes/restarts/retries (not isolated idle ticks where recovery is trivial).
4. **Historical bug cross-check**: Compare injected faults against `scripts/mine_bugfixes.py --limit 100 --diff-top 15` and flag major historical failure modes still missing a fault seam.

---

### Reviewer 3: State & Oracle Depth Auditor (深度审查状态检查)
**Question**: *Do the state checks catch silent corruption, regressions, and liveness bugs across sibling operations—or do they only assert "didn't panic" / tautologies?*

1. Run the mechanical double-run determinism check:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> determinism --run-cmd "<fixed_seed_cmd_with_{report}>"
   ```
   - Any digest divergence across 2 runs of the same seed is a **HARD FAIL**.
2. **Anti-tautology, cadence & sibling audit**: Inspect `InvariantOracle` (or equivalent assertion layer):
   - Confirm invariants run **after every step** AND **after unassisted natural quiescence (`quiesce_natural`)** — not only once at the end after artificial cleanup.
   - Flag tautological checks (comparing fake state against itself, skipping checks on error paths, silently swallowing mismatches) and sibling entity types omitted from durability/RYW checks.
3. **Six-dimension state-check completeness**:
   - **Monotonicity & Read-Your-Writes (RYW)**: revisions/cursors/timestamps never regress; acknowledged writes never vanish from client views.
   - **At-Most-Once Idempotency**: retried `request_key` mutations produce `<= 1` effect always and `== 1` once acknowledged.
   - **Cross-Node Convergence & Durability**: after healing, client/server snapshots match; committed entities survive SIGKILL/restart with zero stuck `starting`/`delivering`/`InFlight` rows.
   - **Liveness & Resource Bounds**: no leaked orphan processes/sessions; terminal auth failures (`AuthFailed`) issue **0** background dials; concurrency caps never oversubscribe.
   - **Storage Integrity & Secret Hygiene**: DB integrity + foreign-key checks run on every node; recursive scan confirms zero plaintext secret leaks in snapshots/logs/outbox.
   - **Shadow Projection Parity**: backend-coupled UI/read models stay consistent with authoritative server state.
4. **Oracle-Targeted Sabotage Probe (Executed Proof)**:
   - Mutate 1 line in production code that causes **silent state corruption without panicking** (e.g., allow a stale snapshot overwrite or drop a monotonic timestamp clamp) and run `verify_dst.py sabotage`.
   - Confirm the **Oracle itself catches it** (not an accidental panic).

---

## Subagent Structured Return Contract

Each reviewer MUST return a concise JSON object (no invented files, no extra receipt files):

```json
{
  "reviewer": "wiring | faults | oracle",
  "verdict": "PASS | FAIL",
  "proof_type": "executed | static-only",
  "commands_run": ["..."],
  "reviewed_files": ["exact/repo/relative/paths/actually/read"],
  "findings": [
    {
      "severity": "blocking | advisory",
      "title": "...",
      "location": "path:line",
      "evidence": "concrete source/command proof",
      "counterevidence": "strongest alternative explanation checked",
      "remediation": "concrete fix"
    }
  ],
  "resolved_questions": [
    {"question": "...", "reason_ruled_out": "source-backed explanation"}
  ]
}
```

## Optional Multi-Pass Deepening (`--deep`)

When the user requests a deep or exhaustive verification pass:
1. Run Pass 1 normally (all 3 zero-bias reviewers in parallel).
2. If Pass 1 returns `PASS` (or after gaps are fixed), run Pass 2 passing **only the titles and file locations already covered in Pass 1** so reviewers hunt strictly for uncovered sibling operations, second-order crash windows, and subtle oracle gaps.
3. **Auto-stop**: Stop immediately as soon as a pass adds **0 new blocking findings**, or at `max_passes = 3`.

## Final Synthesis (Coordinator)

Merge all reviewer outputs into one table:

| Audit Dimension | Reviewer | Proof Type | Mechanical Gate | Verdict | Blocking Gaps |
| --- | --- | --- | --- | --- | --- |
| 1. Real-Logic Wiring | Reviewer 1 | `executed` / `static-only` | `imports` + `sabotage` | `PASS` / `FAIL` | ... |
| 2. Fault Injection Depth | Reviewer 2 | `executed` / `static-only` | `telemetry` | `PASS` / `FAIL` | ... |
| 3. State & Oracle Depth | Reviewer 3 | `executed` / `static-only` | `determinism` + `sabotage` | `PASS` / `FAIL` | ... |

Final verdict: **APPROVED** (all 3 `PASS`, all 3 `proof_type == "executed"`, and `git status` clean) or **CHANGES REQUESTED** (route exact blocking findings back to `dst-build`).
