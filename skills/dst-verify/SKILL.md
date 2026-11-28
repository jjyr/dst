---
name: dst-verify
description: Independent adversarial audit for Deterministic Simulation Testing (DST). Proves a simulation harness genuinely executes real production logic—not simulated theater—using mechanical import checks, same-seed double-run digest verification, Armed-vs-Fired telemetry gates, and auto-reverted production sabotage probes.
---

# DST Verify — Anti-Theater & Real-Logic Audit

Run this skill in a **fresh, independent reviewer subagent** whenever a DST harness is created or substantially expanded. Your job is adversarial: **assume the simulation might be theater until proven otherwise.**

Read [references/principles.md](references/principles.md) first.

## Five Mandatory Verification Checks

### 1. Real-Logic Import & Call-Graph Audit (Mechanical)
Verify the harness actually imports and drives production packages rather than reimplementing toy state machines inside `sim/`:
```sh
python3 scripts/verify_dst.py --repo <repo> imports --sim-dir <sim_dir>
```
Then inspect the main `SimWorld` / step driver files manually to confirm:
- Real production handlers, state machines, storage layer, and client/protocol codecs are invoked.
- Fakes exist **only** at true external OS boundaries (clock, network, subprocess, third-party HTTP APIs).

### 2. Same-Seed Double-Run Determinism Check (Mechanical)
Run the exact same fixed seed twice and verify byte-identical digests/output:
```sh
python3 scripts/verify_dst.py --repo <repo> determinism --run-cmd "<fixed_seed_cmd_with_{report}>"
```
Any divergence is a hard **FAIL** — fix the nondeterminism leak before continuing.

### 3. Honesty Telemetry Check (`Armed-vs-Fired` & `never!`) (Mechanical)
Run the simulation emitting a JSON report into `$TMPDIR` and validate mechanically:
```sh
python3 scripts/verify_dst.py --repo <repo> telemetry --report-json "$TMPDIR/dst-report.json"
```
Confirm:
- Zero vacuous faults (`armed > 0 && fired == 0`).
- Zero negative-gate violations (`exec.blocked_command == 0` / zero escaped OS calls).

### 4. Production Sabotage / Mutation Probe (Gold Standard)
Prove the oracle and scenarios actually detect broken production logic:
1. Pick **1–2 critical production invariants** (e.g., a revision/conflict check, an idempotency guard, a crash-recovery cleanup, or a monotonic timestamp check) in **real production code** (NEVER inside `sim/`).
2. Make a minimal 1-line temporary mutation in the production file to break that invariant.
3. Run the mechanical sabotage verifier (it asserts DST **fails** with non-zero exit AND **unconditionally reverts** the file via `git checkout --`):
   ```sh
   python3 scripts/verify_dst.py --repo <repo> sabotage --sim-dir <sim_dir> --run-cmd "<dst_cmd>"
   ```
4. If DST still passes under the production mutation -> **HARD FAIL (Simulated Theater)**. Report exactly why the harness missed the bug and bounce back to `dst-build`.

### 5. Historical Bugfix Coverage Spot-Check
Compare the harness against the top historical bugs from `dst-mine` (or run `scripts/mine_bugfixes.py --limit 50 --top 10`):
- For at least 3 high-signal historical bugs, confirm a concrete scenario/fault/oracle exists that would catch each bug if reintroduced.

## Verdict Format

Report a crisp table of all 5 checks (`PASS` / `FAIL` with exact command outputs and file paths) and a clear final verdict: **APPROVED** or **CHANGES REQUESTED**. Verify `git status` is clean after sabotage rollback.
