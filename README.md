# DST — Deterministic Simulation Testing Skill Pack

A zero-intrusion, cross-language Agent Skill pack for designing, building, auditing, and debugging **Deterministic Simulation Testing (DST)** harnesses across **Rust, Go, TypeScript/JavaScript, Python, C/C++, Java, Kotlin, Scala, C#, Zig, Swift, Ruby, Elixir, and PHP** projects.

It combines **1 orchestrator skill + 5 focused sub-skills** with **4 zero-dependency Python scripts** so mechanical checks stay deterministic and honest while agents focus strictly on architecture, code, and failure judgment.

- **Zero intrusion (sandbox-safe external storage)**: Never drops config files (`.dst.json`, scratch plans, or triage dumps) into target repositories and never writes under `~/.local` by default. Keeps revision-pinned `blueprint.md`, `coverage_ledger.jsonl`, and `exclusions.json` in `<tempdir>/dst-state/<repo>-<hash>/` (override via `DST_STATE_DIR` for custom durable storage) and disposable outputs in `<tempdir>/dst-tmp-<repo>-<hash>/`.
- **History-driven**: Mines recent production-code bugfix commits (stripping docs, assets, lockfiles, and test-only commits) into explicit `coverage_ledger.jsonl` seed rows so DST targets real failure modes and never silently drops them.
- **Anti-theater verification**: Uses mechanically sized read-only independent reviewer(s) (`preflight` Tier S/M/L), centralized mechanical gates (`imports`, `determinism`, `telemetry`, isolated worktree + compile-checked `sabotage`), and deterministic `reconcile` finalization (with a bounded 2-round repair loop) to prove the simulation drives real production logic.
- **Read-only triage & contract-verified remediation**: `dst-triage` stays strictly read-only (parallel-safe across multiple failing seeds) to separate nondeterminism leaks, unfaithful fakes, over-strict oracles, and real business-logic bugs; `dst-fix` enforces a Patch Contract, anti-weakening sabotage proofs, sibling/chaos verification, and regression corpus lock-in (requiring explicit approval before patching confirmed `PROD_BUG` logic).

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
Use $dst to design and build deterministic simulation testing for this repository.
Use $dst-mine to scan nondeterminism leaks and mine recent bugfixes.
Use $dst-verify to audit whether our simulation actually tests real production logic.
Use $dst-triage to investigate failing seed 42 in scenario chaos.
Use $dst-fix to implement and verify the fix for triaged seed 42.
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```
