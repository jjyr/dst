---
name: dst-feedback
description: Generalize confirmed bugs from external code review, PR review, production incidents, or user reports into reusable DST primitives (failpoints, chaos ops, invariants) and integrate them into random-seed Swarm chaos so seeds naturally combine error paths. Use when feeding a real-world bug back into DST.
---

# DST Feedback — Bug-to-Swarm Generalization

Turn a confirmed bug (from external code review, PR comment, production incident, or user report) into **permanent regression coverage + generalized random-seed Swarm chaos**.

Read [references/feedback.md](references/feedback.md) and [references/principles.md](references/principles.md) first.

## Workflow

1. **Register & Scope Check**:
   - Extract the trigger, affected production boundary, and violated invariant from the bug/review report.
   - Register a lightweight `feedback` row in `<persistent_dir>/coverage_ledger.jsonl` via `scripts/verify_dst.py ledger --action init --feedback-json <path>`.
   - If the target repo has **no DST harness yet**, bootstrap from this bug by routing to scoped `dst-mine` + `dst-build` (Waves 1–4).
   - If DST cannot realistically model the trigger, close the row as `not_applicable` or `deferred` with a concrete reason and stop.

2. **Bug Anatomy & Gap Analysis ("Why Did DST Miss It?")**:
   - Classify the missing DST layers (`seam`, `failpoint`, `chaos_op`, `oracle`, `swarm_weight`).
   - Audit **sibling paths** sharing the same transaction, lock, state machine, or dual-write boundary.
   - Distill composable primitives (`Fault`, `Chaos Op`, `Oracle`) — **do not** build an isolated static parameter matrix that only injects one fault in isolation.

3. **Build Regression + Wire Into Random-Seed Swarm (`dst-build`)**:
   - Add a minimal deterministic regression for the original bug and lock it into `corpus/regressions.txt`.
   - **Mandatory red-green proof**: reproduce the failure on unpatched code, or — if the fix is already merged — prove via `scripts/verify_dst.py sabotage --worktree` that reverting/mutating the fix makes the new test/oracle fail (`PASS_BUG_CAUGHT`).
   - Integrate the generalized failpoint, chaos op, and universal oracle into the Wave 4 **random-seed Swarm loop** (calibrating fault/cost weights from real observations and adding a deterministic guaranteed slot when compound probability is too low for random seeds to hit reliably) so random seeds combine the new failure mode with existing faults (restarts, partitions, clock skew, storage errors, concurrent sibling ops).

4. **Run Random-Seed Swarm Batch, Verify & Hand Off**:
   - Run a multi-seed random batch and verify mechanically via:
     - `scripts/verify_dst.py determinism` (same-seed double-run digest),
     - `scripts/verify_dst.py telemetry --report-json <batch> --require-fault <name> --require-oracle <name>` (add `--min-co-occurring <N>` when multiple faults exist in the harness), and
     - `scripts/verify_dst.py sabotage` (compile + bug-caught proof).
   - Route any **new** failing seeds uncovered by random-seed combinations to **`dst-triage`** -> **`dst-fix`** -> `corpus/regressions.txt`.
   - Close the ledger row with `scripts/verify_dst.py ledger --action close` and hand off to **`dst-verify`** (`reconcile --ledger <path> --feedback-row <row_id>`) for independent read-only review.

## Output Contract

Always report:
- **Ledger row & disposition**: `row_id`, `status`, `gap_types`, and `primitives` added
- **Fixed regression & red-green proof**: `corpus/regressions.txt` entry + pre-fix failure or `sabotage` result
- **Random-seed Swarm integration**: how the generalized fault/op/oracle participates in random-seed combinations, batch seed count, `multi_fault_seeds` / `co_occurring_seeds_by_fault` telemetry summary, and any new bugs discovered
