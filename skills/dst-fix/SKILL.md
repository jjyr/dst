---
name: dst-fix
description: Safely implement and verify a minimal, repository-native fix for a triaged Deterministic Simulation Testing (DST) failure (NON_DETERMINISTIC_LEAK, HARNESS_FAKE_BUG, OVERSTRICT_ORACLE, or approved PROD_BUG). Enforces a Patch Contract, anti-weakening sabotage proofs, change-aware sibling and chaos verification, ordered validation gates, and permanent regression corpus lock-in.
---

# DST Fix — Contract-Verified Minimal Remediation

Turn a triaged DST failure into a minimal, repository-native, mechanically verified fix without weakening invariants or introducing regressions.

Read [references/principles.md](references/principles.md) first.

## Authorization & Serialization Rules

- **Harness-side verdicts** (`NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, `OVERSTRICT_ORACLE`): may run directly once `dst-triage` has produced a concrete root-cause verdict.
- **Production business-logic bugs (`PROD_BUG`)**: require explicit user approval (or an upfront user instruction authorizing automatic production fixes) before editing production source. Never silently alter business semantics during a soak or audit run.
- **Serialize fixes**: Never patch multiple triaged bugs concurrently in the same working tree. Apply, verify, and lock one fix at a time (or work in isolated git worktrees).

## Judgment Priority Order

Evaluate every candidate fix in strict order — never trade an earlier property for a later one:

1. The triaged failure actually reproduces on the current checkout (confirm before editing; return `NO_CHANGE` if already fixed with proof).
2. The fix completely closes the broken invariant, determinism leak, or contract mismatch.
3. Legitimate behavior, public APIs, storage/wire compatibility, and error semantics are preserved.
4. Every ordered verification gate passes (original seed, fresh chaos batch, determinism, telemetry, and repository tests).
5. The patch is minimal and repository-native (no unrelated refactors, no speculative cleanup, no weakening of Oracles or fault injection to make tests pass).

## Step 1: Establish the Patch Contract (Before Editing)

Before touching any source file, load the validated `<temporary_dir>/triage-verdict-<fp>.json` (verify via `scripts/triage_seed.py --repo <repo> validate-verdict --verdict-json <path>` if not already checked) and re-run `scripts/triage_seed.py --repo <repo> repro` if reproduction on the current `HEAD` was not already executed:

- **Verdict & root cause**: exact `file:line`, failing scenario/seed/ops, and shrunk op sequence
- **Broken invariant & narrowest boundary**: the exact state transition, lock/transaction boundary, seam, or contract where enforcement belongs
- **Compatibility & legitimate behavior**: public APIs, persisted schemas, error semantics, and valid flows that must remain intact
- **Sibling surface**: sibling operations sharing the same boundary (`create`/`update`/`delete`/`retry`, reconnect/re-pair, sibling write endpoints) to inspect for the same bug class

**Decision gate**: If completely closing a `PROD_BUG` requires an unresolved product policy, wire/storage compatibility break, or cross-subsystem ownership decision, **stop and return `BLOCKED`** with the concrete options and tradeoffs instead of guessing.

## Step 2: Implement Minimal Repository-Native Fix

Follow the rule for the triaged verdict:

- **`NON_DETERMINISTIC_LEAK`**: Replace the stray wall-clock, unseeded RNG, global mutable static, or unordered map iteration with the existing instance-scoped seam. Confirm `scripts/audit_nondeterminism.py --repo <repo> --scope <touched_dirs>` reports 0 leaks on the touched path.
- **`HARNESS_FAKE_BUG`**: Fix the fake to match the real OS/protocol/database contract and add a concise inline comment citing that contract.
- **`OVERSTRICT_ORACLE`**: Refine the Oracle assertion to express the true domain guarantee with an inline comment citing the contract. **Mandatory anti-weakening rule**: run a 1-line compiled production sabotage check in an isolated worktree to prove the relaxed Oracle still catches real invariant violations:
  ```sh
  python3 scripts/verify_dst.py --repo <repo> sabotage \
    --worktree --patch-file "<temporary_dir>/oracle-sabotage.patch" \
    --sim-dir <sim_dir> \
    --build-cmd "<compile_only_cmd>" \
    --run-cmd "<dst_cmd>" \
    --expect-pattern "<oracle_regex>"
  ```
- **`PROD_BUG`**: Apply the smallest repository-native fix at the true enforcement boundary using existing helpers/transactions. Preserve unrelated local changes. Never weaken an Oracle assertion or silence a fault to make the failing seed pass.

## Step 3: Ordered Verification Gates (Fail-Closed)

Run these gates strictly in order. Treat any earlier failure as disqualifying — revise only the candidate fix or return `BLOCKED`:

1. **Diff hygiene & buildability**: Inspect `git diff` for unrelated changes; run the narrowest compile/type/build check.
2. **Failure closure**: Re-run the exact original failing seed command AND the shrunk reproduction — both must now pass cleanly.
3. **Change-aware sibling & chaos review**: Re-read the final diff skeptically without relying on the initial hypothesis. Audit direct callers and sibling operations sharing the modified boundary, and run a **fresh batch of chaos seeds** (new seeds beyond the single failing seed) to verify no adjacent state-machine regressions or bypasses remain.
4. **Full DST honesty gates**:
   ```sh
   python3 scripts/verify_dst.py --repo <repo> determinism --run-cmd "<fixed_seed_cmd_with_{report}>"
   python3 scripts/verify_dst.py --repo <repo> telemetry --report-json "<temporary_dir>/dst-report.json"
   ```
   Confirm byte-identical determinism, 0 vacuous faults (`armed > 0 && fired == 0`), 0 `never!` violations, and a green full DST suite.
5. **Repository checks**: Run the owning package's unit/integration tests and applicable linters/checkers.
6. **Anti-weakening & regression validity**:
   - For `OVERSTRICT_ORACLE`: isolated worktree `sabotage` returned `PASS_BUG_CAUGHT` (compile succeeded + expected Oracle error matched).
   - For `PROD_BUG`: confirmed the failing seed reproduced before the patch (or fails if the fix is reverted) and now passes.

## Step 4: Lock Into Regression Corpus

For every confirmed **`PROD_BUG`** (and any subtle `NON_DETERMINISTIC_LEAK` or edge-case seed worth guarding permanently), deduplicate and append the seed to `corpus/regressions.txt`:

```sh
python3 scripts/triage_seed.py record \
  --corpus <path/to/regressions.txt> \
  --scenario <scenario> \
  --seed <seed> \
  --ops <ops> \
  --note "<concise root cause>"
```

If fixing the failure also exposed a **missing general fault class, sibling boundary, or Swarm dimension** that random seeds cannot yet explore, hand that generalization gap off to **`dst-feedback`** (otherwise `corpus/regressions.txt` + fresh chaos completes remediation).

## Outcome & Output Contract

Always conclude with:
- **Outcome**: `FIXED`, `NO_CHANGE`, or `BLOCKED`
- **Verdict addressed** & Patch Contract summary (root-cause `file:line`, broken invariant, preserved behavior)
- **Files changed** and why the fix is the narrowest complete repository-native change (or the unresolved product/compatibility decision if `BLOCKED`)
- **Ordered verification results**: exact commands run and their `pass` / `fail` / `unknown` outcomes across all gates (never omit or disguise unrun checks)
- **Sibling & fresh-chaos check**: sibling paths audited and fresh chaos seeds executed
- **Regression corpus status**: `corpus/regressions.txt` entry recorded (or why N/A)
