---
name: dst-triage
description: Read-only diagnosis of a failing Deterministic Simulation Testing (DST) seed to determine whether the root cause is a nondeterminism leak, an unfaithful harness/fake, an over-strict oracle, or a real production business-logic bug. Automates 3x repeatability checks, shrinking, $TMPDIR context packaging, and structured handoff with change_conditions to dst-fix.
---

# DST Triage — Read-Only Failure Diagnosis (Harness vs Business Bug)

Use this skill whenever a DST scenario, chaos seed, or CI soak run fails. Never guess from a raw 60-op log — follow this strict **read-only** 3-step elimination protocol.

**Read-only boundary**: `dst-triage` NEVER edits production code, harness code, or `corpus/regressions.txt`. Because it is strictly read-only, when **multiple distinct failing seeds** surface at once, dispatch **1 dedicated read-only triage worker per seed** (each writing its own `$TMPDIR` packet) so attention is not diluted across bugs; hand off approved fixes serially to **`dst-fix`** afterward.

Read [references/principles.md](references/principles.md) first.

## Step 1: Mechanical Pre-Triage (3x Repeatability + Shrink + Context)

Run the bundled pre-triage script first (writes its context packet strictly to `$TMPDIR`, never inside the repo):

```sh
python3 scripts/triage_seed.py --repo <repo> repro \
  --run-cmd "<failing_seed_cmd>" \
  --shrink-cmd "<optional_shrink_cmd>"
```

Check the classification immediately:
- **`NOT_REPRODUCED`**: Verify exact binary/commit/seed/ops flags. If it fails intermittently on the same seed, treat as `NON_DETERMINISTIC_LEAK`.
- **`NON_DETERMINISTIC_LEAK`** (3 runs yielded different exit codes or failure fingerprints): **STOP business-logic debugging.** Run `scripts/audit_nondeterminism.py` on the touched files to locate the stray wall-clock, unseeded RNG, global static, or map-iteration leak, and emit a `NON_DETERMINISTIC_LEAK` handoff for `dst-fix`.
- **`DETERMINISTIC_FAILURE`** (3/3 identical failure): Proceed to Steps 2–3 using the shrunk reproduction trace.

## Step 2: Fake & Fault Fidelity Audit (Could This Happen in Reality?)

Trace the exact minimal sequence of external events leading up to the failure (network drops/reorders, storage faults, clock jumps, crash points, external API responses) and compare against real OS/protocol/database contracts:
- **Impossible in real life?** (e.g., fake violated SQLite transaction atomicity, returned a corrupted frame real TLS/TCP rejects, or invented a state the real external service cannot emit) -> Verdict: **`HARNESS_FAKE_BUG`**. Cite the exact real-world OS/protocol contract the fake violated and hand off to `dst-fix`.
- **Plausible in real life?** (e.g., `SQLITE_BUSY`, backward NTP clock jump, packet reorder, half-open blackhole, SIGKILL right after remote write before DB commit, stale reconnect racing re-pair) -> Keep going; strong signal of a real production bug!

## Step 3: Oracle Contract Audit (Real Guarantee vs Implementation Assumption?)

Inspect the failing assertion in the Oracle:
- **Does it express a real user/system guarantee?** (e.g., monotonic reads, Read-Your-Writes, no duplicate external side effects, no leaked orphan processes, DB foreign-key integrity, zero background dials after auth revocation) -> Verdict: **`PROD_BUG`**.
- **Does it encode an overly rigid internal assumption?** (e.g., miscounting an intentionally exempted/slot-released resource against a concurrency cap) -> Verdict: **`OVERSTRICT_ORACLE`**.
  - **Anti-weakening prep**: Document the exact domain contract justifying the narrower assertion AND specify a concrete 1-line compiled production sabotage mutation (target `file:line`, mutation, and expected Oracle regex) so `dst-fix` can prove the relaxed Oracle still catches real invariant violations.

## Triage Output Format (Handoff Contract)

Write a canonical v2 verdict JSON (`kind: "dst.triage.verdict"`, see [references/protocol.md](references/protocol.md)) to `<temporary_dir>/triage-verdict-<fp>.json` and validate it mechanically before handoff:

```sh
python3 scripts/triage_seed.py --repo <repo> --format json validate-verdict \
  --verdict-json "<temporary_dir>/triage-verdict-<fp>.json"
```

Always conclude with a compact, self-contained summary referencing the validated verdict JSON:
- **Verdict**: one of `PROD_BUG`, `NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, or `OVERSTRICT_ORACLE`
- **Proof type**: `executed` (3x repro + shrink) vs `static-only`
- **Reproduction metadata**: exact `--run-cmd`, scenario, seed, ops, `$TMPDIR` triage packet path, validated verdict JSON path, and minimal shrunk op sequence
- **Root cause**: exact `file:line` and violated invariant or contract
- **Evidence** supporting the verdict AND **strongest counterevidence** (why the alternative harness/prod hypothesis was ruled out)
- **Change conditions** (mandatory for `HARNESS_FAKE_BUG` / `OVERSTRICT_ORACLE`: the exact real-world OS/protocol condition that would flip this verdict to `PROD_BUG`)
- **Recommended fix boundary**: narrowest candidate fix, sibling operations sharing the same boundary, any unresolved product/API/compatibility decisions, and (for `OVERSTRICT_ORACLE`) the proposed production sabotage probe
- **Next step**: Route harness verdicts (`NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, `OVERSTRICT_ORACLE`) to **`dst-fix`**; for **`PROD_BUG`**, present the verdict and recommended fix boundary to the user and invoke **`dst-fix`** after approval (unless automatic production fixes were explicitly authorized upfront)
