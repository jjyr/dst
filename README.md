# DST — Deterministic Simulation Testing Skill Pack

**English** | [简体中文](README.zh-CN.md)

Build deterministic simulation tests for your project from scratch. The `dst` skill helps you choose what to test, build a harness around your production code, and replay failures by seed.

Supported languages include **Rust, Go, TypeScript/JavaScript, Python, C/C++, Java, Kotlin, Scala, C#, Zig, Swift, Ruby, Elixir, and PHP**.

It combines **1 orchestrator skill + 6 focused sub-skills** with **4 zero-dependency Python scripts** so mechanical checks stay deterministic and honest while agents focus strictly on architecture, code, and failure judgment.

- **Build DST from scratch**. Start with one production workflow. Use the `dst` skill to bring time and randomness under test control, inject faults, and check that the workflow preserves its invariants.
- **History-driven**: Mines recent production-code bugfix commits (stripping docs, assets, lockfiles, and test-only commits) into explicit `coverage_ledger.jsonl` seed rows so DST targets real failure modes and never silently drops them.
- **Anti-theater verification**: Uses mechanically sized read-only independent reviewer(s) (`preflight` Tier S/M/L), centralized mechanical gates (`imports`, `determinism`, `telemetry`, isolated worktree + compile-checked `sabotage`), and deterministic `reconcile` finalization (with a bounded 2-round repair loop) to prove the simulation drives real production logic.
- **Read-only triage & contract-verified remediation**: `dst-triage` stays strictly read-only (parallel-safe across multiple failing seeds) to separate nondeterminism leaks, unfaithful fakes, over-strict oracles, and real business-logic bugs; `dst-fix` enforces a Patch Contract, anti-weakening sabotage proofs, sibling/chaos verification, and regression corpus lock-in (requiring explicit approval before patching confirmed `PROD_BUG` logic).
- **Bug-to-Swarm generalization**: `dst-feedback` turns bugs found in external code review, PR review, production incidents, or user reports into reusable failpoints, chaos ops, and global invariants wired directly into the random-seed Swarm loop (with `sabotage` red-green proof and batch `telemetry` checks) so random seeds naturally combine new and existing error paths.

## Install

Install via [`vercel-labs/skills`](https://github.com/vercel-labs/skills):

```sh
npx skills add jjyr/dst
```

Or install locally from this checkout:

```sh
npx skills add /Users/jjy/Workspace/dst -g
```

List included skills:

```sh
npx skills add /Users/jjy/Workspace/dst --list
```

## Skills

| Skill | Role | When to use |
| --- | --- | --- |
| `dst` | Orchestrator | End-to-end DST adoption or routing to the right sub-skill |
| `dst-mine` | Read-only Recon (2 parallel agents) | Scan nondeterminism leaks + mine recent production bugfixes into a compact blueprint |
| `dst-build` | Implementation | Build seams, real-logic harness, oracles, per-instance failpoints, chaos, and shrinker in 4 waves |
| `dst-verify` | Dynamically Sized Read-Only Auditors + Mechanical Finalizer | Mechanically sizes Tier S/M/L read-only reviewer(s) across (1) real-logic wiring, (2) fault-injection realism & sibling ops, and (3) state/oracle depth, then runs centralized worktree sabotage and `reconcile` |
| `dst-triage` | Read-Only Failure Debugger | Strictly read-only diagnosis of failing seeds (3x stability, shrink, Fake/Oracle vs production bug verdict, `change_conditions`, parallel-safe across seeds) |
| `dst-fix` | Contract-Verified Remediator | Implements minimal repository-native fixes for triaged failures with Patch Contract, anti-weakening sabotage proofs, sibling & fresh-chaos checks, and `corpus/regressions.txt` lock-in |
| `dst-feedback` | Bug-to-Swarm Generalizer | Turns external code review defects, incidents, and user bugs into generalized failpoints, chaos ops, and invariants integrated into random-seed Swarm chaos (with `sabotage` proof and batch `telemetry` verification) |

## Scripts (Python 3 stdlib only)

Canonical scripts and references live under `scripts/` and `references/` and are synced into each self-contained `skills/<name>/` directory as real files (zero symlinks, so `npx skills add` installs cleanly with zero warnings across macOS, Linux, and Windows):

```sh
python3 tools/sync_skills.py        # sync root scripts/ & references/ into skills/*/
python3 tools/sync_skills.py --check
```

- `scripts/audit_nondeterminism.py`: Polyglot scanner for wall-clock calls, unseeded RNG/UUID/map iteration, raw OS exec/network I/O, process-global mutable state, and dual-write crash window candidates.
- `scripts/mine_bugfixes.py`: Extracts recent bugfix commits touching **production source files only**, filters out non-code noise, scores concurrency/crash/sync signals, and emits code-only diff hunks.
- `scripts/verify_dst.py`: Mechanical integrity & orchestration gates (`state-paths` with drift checks, `preflight` dynamic tier sizing, `imports`, `determinism`, `telemetry`, isolated worktree + compile-checked `sabotage`, `ledger` seed closure, and `reconcile` deterministic finalizer).
- `scripts/triage_seed.py`: Mechanical failure pre-triage (`repro` with 3x repeatability + shrink + `$TMPDIR` context packet, and `record` for regression corpus maintenance).

## Quick Start

```text
Use the dst skill to design and build deterministic simulation testing for this repository.
Use the dst-mine skill to scan nondeterminism leaks and mine recent bugfixes.
Use the dst-verify skill to audit whether our simulation actually tests real production logic.
Use the dst-triage skill to investigate failing seed 42 in scenario chaos.
Use the dst-fix skill to implement and verify the fix for triaged seed 42.
Use the dst-feedback skill to generalize this code review bug into random-seed DST chaos.
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```
