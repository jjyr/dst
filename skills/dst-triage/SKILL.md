---
name: dst-triage
description: Diagnose a failing Deterministic Simulation Testing (DST) seed and determine whether the root cause is a nondeterminism leak, an unfaithful harness/fake, an over-strict oracle, or a real production business-logic bug. Automates 3x repeatability checks, shrinking, $TMPDIR context packaging, change_conditions, and regression corpus recording.
---

# DST Triage — Harness Bug vs Business-Logic Bug

Use this skill whenever a DST scenario, chaos seed, or CI soak run fails. Never guess from a raw 60-op log — follow this strict 5-step elimination protocol.

When **multiple distinct failing seeds** surface at once, dispatch **1 dedicated read-only triage worker per seed** (each writing its own `$TMPDIR` packet) so attention is not diluted across bugs; serialize production fixes afterward.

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
- **`NON_DETERMINISTIC_LEAK`** (3 runs yielded different exit codes or failure fingerprints): **STOP business-logic debugging.** Run `scripts/audit_nondeterminism.py` on the touched files, find the stray wall-clock, unseeded RNG, global static, or map-iteration leak, and fix determinism first.
- **`DETERMINISTIC_FAILURE`** (3/3 identical failure): Proceed to Steps 2–4 using the shrunk reproduction trace.

## Step 2: Fake & Fault Fidelity Audit (Could This Happen in Reality?)

Trace the exact minimal sequence of external events leading up to the failure (network drops/reorders, storage faults, clock jumps, crash points, external API responses) and compare against real OS/protocol/database contracts:
- **Impossible in real life?** (e.g., fake violated SQLite transaction atomicity, returned a corrupted frame real TLS/TCP rejects, or invented a state the real external service cannot emit) -> Verdict: **`HARNESS_FAKE_BUG`**. Fix the fake to match the real contract and document why.
- **Plausible in real life?** (e.g., `SQLITE_BUSY`, backward NTP clock jump, packet reorder, half-open blackhole, SIGKILL right after remote write before DB commit, stale reconnect racing re-pair) -> Keep going; strong signal of a real production bug!

## Step 3: Oracle Contract Audit (Real Guarantee vs Implementation Assumption?)

Inspect the failing assertion in the Oracle:
- **Does it express a real user/system guarantee?** (e.g., monotonic reads, Read-Your-Writes, no duplicate external side effects, no leaked orphan processes, DB foreign-key integrity, zero background dials after auth revocation) -> Verdict: **`PROD_BUG`**.
- **Does it encode an overly rigid internal assumption?** (e.g., miscounting an intentionally exempted/slot-released resource against a concurrency cap) -> Verdict: **`OVERSTRICT_ORACLE`**.
  - **Anti-weakening rule**: Before relaxing any Oracle assertion, document the exact domain contract justifying the change AND run a 1-line compiled production sabotage check (`scripts/verify_dst.py sabotage --worktree --patch-file <patch> --build-cmd "<build>" --run-cmd "<dst_cmd>" --expect-pattern "<oracle_regex>"`) to prove the relaxed Oracle still catches real violations!

## Step 4: Fix & Verify

- If **`PROD_BUG`**: Fix the production code, verify the failing seed passes, and verify the full DST gate stays green.
- If **`HARNESS_FAKE_BUG`** or **`OVERSTRICT_ORACLE`**: Fix the harness/fake/oracle with a clear comment citing the real-world contract, and re-run the seed + full DST gate.

## Step 5: Lock Into Regression Corpus

For every confirmed **`PROD_BUG`** (and any tricky edge-case seed worth keeping), record the seed permanently:

```sh
python3 scripts/triage_seed.py record \
  --corpus <path/to/regressions.txt> \
  --scenario <scenario> \
  --seed <seed> \
  --ops <ops> \
  --note "<concise root cause>"
```

## Triage Output Format

Always conclude with:
- **Verdict**: one of `PROD_BUG`, `NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, or `OVERSTRICT_ORACLE`
- **Proof type**: `executed` (3x repro + shrink + fix verification) vs `static-only`
- **Minimal reproducing sequence** & root-cause `file:line`
- **Evidence** supporting the verdict AND **strongest counterevidence** (why the alternative harness/prod hypothesis was ruled out)
- **Change conditions** (mandatory for `HARNESS_FAKE_BUG` / `OVERSTRICT_ORACLE`: the exact real-world OS/protocol condition that would flip this verdict to `PROD_BUG`)
- **Fix summary** & regression corpus status (and any `resolved_questions` if an initial hypothesis was disproved)
