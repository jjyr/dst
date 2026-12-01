# Generalizing Real-World Bugs Into Random-Seed DST

Use this workflow whenever a bug is discovered outside DST — in **external code review, PR review, production incidents, or user bug reports** — or when a DST failure reveals a missing general fault class.

The goal is **not** to write an isolated one-off unit test or a static Cartesian table of parameters. The goal is to **generalize the bug into composable DST primitives (`Fault`, `Chaos Op`, `Oracle`) and wire them into the random-seed Swarm engine** so random seeds naturally combine this new failure mode with existing faults (restarts, network partitions, clock skew, storage errors, and concurrent sibling operations).

---

## 1. Register the Finding (Lightweight External Ledger)

Resolve external state paths first (`scripts/verify_dst.py --repo <repo> state-paths --mkdir`). Write a minimal findings JSON to `$TMPDIR` and register it into `<persistent_dir>/coverage_ledger.jsonl`:

```json
{
  "findings": [{
    "source_kind": "review",
    "source_ref": "ext-review-pr-42-comment-7",
    "summary": "External write succeeds, then crash before recording completion causes duplicate charge on retry",
    "boundary": "src/billing/charge.py:80",
    "invariant": "at_most_once"
  }]
}
```

- `source_kind`: one of `review`, `incident`, `user_report`, `dst_failure`.
- `source_ref`: stable unique identifier for idempotent re-imports (re-importing preserves existing disposition).

```sh
python3 scripts/verify_dst.py --repo "$repo" --format json ledger \
  --action init --feedback-json "$finding_json"
```

If the repository has **no DST harness yet**, do not abort: use this bug's boundary, trigger, and invariant as the seed for a scoped `dst-mine` + `dst-build` minimal closed loop (Waves 1–4).

If DST genuinely cannot model the trigger (e.g., pure CSS layout or third-party SaaS UI), close the row explicitly instead of faking coverage:

```sh
python3 scripts/verify_dst.py --repo "$repo" ledger --action close \
  --row-id "$row_id" --status not_applicable --reason "<concrete reason>"
```

---

## 2. Bug Anatomy & Gap Analysis ("Why Did DST Miss It?")

Before editing code, diagnose **why existing random-seed runs did not catch this bug** and classify every gap (`gap_types`):

| Gap Type | Diagnostic Question | How to Generalize Into Random-Seed DST |
| :--- | :--- | :--- |
| `seam` | Did real clock / RNG / I/O / globals hide the bug from simulation? | Bring the boundary behind an instance-scoped deterministic seam (Wave 1). |
| `failpoint` | Was the crash / partial-write / timeout / reorder window never injected? | Add a reusable, parameterized **Failpoint** at that *class* of boundary — and instrument **sibling paths** sharing the same lock, transaction, or dual-write pattern (Wave 3). |
| `chaos_op` | Does the random workload generator never produce the triggering action sequence? | Add the generalized action/pattern (e.g., concurrent duplicate submit, delete-then-recreate, retry-after-timeout) to the Wave 4 random op generator. |
| `oracle` | Did the bug actually happen under chaos, but nothing noticed? | Promote the violated business guarantee into the universal `InvariantOracle` (checked after every step & natural quiescence) or a `never!` negative gate (Wave 2). |
| `swarm_weight` | Did all primitives exist, but random activation probability was too low? | Add or tune a **Swarm Sub-Profile** so seeds randomly enable subsets of faults with higher weight on the new fault/op class (Wave 4). |

**Anti-pattern to avoid**: Do not stop at a standalone deterministic test or a static parameter matrix where each case fires only 1 isolated fault. Always wire the generalized primitives into the main seed-driven Swarm loop so random seeds compose them with other faults.

---

## 3. Implement: Fixed Regression + Swarm Integration

Execute via `dst-build` (reusing existing seams, handlers, and universal oracle):

1. **Fixed Regression + Mandatory Red-Green Proof**:
   - Add a minimal deterministic scenario or seed reproducing the original bug and record it in `corpus/regressions.txt`.
   - **If the bug is not yet fixed**: reproduce the failure first (red), then follow the production fix workflow (`dst-fix` with user approval for `PROD_BUG`), then verify pass (green).
   - **If the fix is already merged in `HEAD`**: you MUST run `scripts/verify_dst.py sabotage --worktree` with a minimal mutation/revert of the fix to prove the new fault/oracle actually catches the bug (`PASS_BUG_CAUGHT`). Never accept a post-fix regression that has never been seen failing.
2. **Swarm Integration (Random-Seed Fault Composition)**:
   - Register the new `Fault` / `Chaos Op` / `Oracle` into the existing Wave 4 random-seed chaos runner.
   - Ensure each random seed draws its active fault subset, weights, and op schedule solely from the seed PRNG (100% deterministic replay by seed).
   - Include a bug-biased Swarm sub-profile (or elevated probability) so PR/nightly random-seed batches reliably combine the new fault with unrelated faults (restarts, partitions, clock jumps, storage `BUSY`/`IOERR`, concurrent sibling endpoints).

---

## 4. Random-Seed Verification & Closure

Run a batch of random seeds (e.g., 50–200 seeds) and emit a canonical v2 `dst.report` JSON containing per-seed `faults`, `oracles`, and `never` counters under top-level `seeds`:

```json
{
  "schema_version": 2,
  "kind": "dst.report",
  "seeds": [
    {
      "seed": 101,
      "faults": {
        "crash_after_external_write": {"armed": 1, "fired": 1},
        "clock_backward_jump": {"armed": 1, "fired": 1}
      },
      "oracles": {"at_most_once": 14},
      "never": {"blocked_command": 0}
    }
  ]
}
```

Run the mechanical gates:

```sh
# 1. Determinism (fixed seed double-run digest)
python3 scripts/verify_dst.py --repo "$repo" --format json determinism \
  --run-cmd "<single-seed-cmd>" > "$det_gate"

# 2. Swarm batch honesty telemetry (0 vacuous, 0 never!, new fault fired, new oracle ran, optional co-occurrence)
python3 scripts/verify_dst.py --repo "$repo" --format json telemetry \
  --report-json "$batch_report" \
  --require-fault "<new_fault>" \
  --require-oracle "<new_oracle>" \
  --min-co-occurring 1 > "$tel_gate"

# 3. Sabotage proof (proves the new oracle/fault catches the bug when mutated)
python3 scripts/verify_dst.py --repo "$repo" --format json sabotage \
  --worktree --patch-file "$revert_patch" \
  --build-cmd "<build-cmd>" --run-cmd "<run-cmd>" \
  --expect-pattern "<invariant-or-error>" > "$sab_gate"
```

- **If the random-seed Swarm batch uncovers new failing seeds**: route each distinct failing seed to **`dst-triage`** (3x stability check + shrink) -> **`dst-fix`** -> lock into `corpus/regressions.txt`.
- **Close the ledger row** once gates pass:

```sh
python3 scripts/verify_dst.py --repo "$repo" ledger --action close \
  --row-id "$row_id" --status covered \
  --coverage-ref "corpus/regressions.txt#<seed> + swarm:<profile>" \
  --gap-type failpoint --gap-type oracle \
  --primitive "fault:<new_fault>" --primitive "oracle:<new_oracle>"
```

- **Independent audit**: hand off the repo, `--sim-dir`, commands, and `--feedback-row "$row_id"` to **`dst-verify`** so an independent read-only reviewer confirms the generalized primitives are genuinely wired into production paths and the random-seed Swarm loop (not theater).
