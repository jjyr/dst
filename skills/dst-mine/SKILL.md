---
name: dst-mine
description: Read-only reconnaissance for Deterministic Simulation Testing (DST). Runs two parallel discovery tracks—polyglot nondeterminism seam scanning and code-only git bugfix history mining—to produce a compact, zero-intrusion DST blueprint in $TMPDIR.
---

# DST Mine — Nondeterminism & Bugfix Recon

Read-only discovery skill. Never modify files in the target repository and never write temporary artifacts inside the repo (write outputs strictly to `$TMPDIR`).

Read [references/principles.md](references/principles.md) before starting.

## Parallel Two-Agent Workflow

Launch two independent read-only subagents in parallel (or run both tracks cleanly if operating solo):

### Track A: Polyglot Nondeterminism & Dual-Write Audit
1. Run the bundled polyglot scanner against the target repo:
   ```sh
   python3 scripts/audit_nondeterminism.py --repo <repo_path> --format markdown
   ```
   (Pass `--scope <dir>` to focus on core stateful modules and skip pure UI/CLI presentation layers.)
2. Inspect the top findings and distinguish:
   - **Must-fix core leaks**: wall-clock calls, unseeded RNG/UUID, raw OS subprocess/socket I/O, process-global mutable statics, and unordered map iteration in stateful/sync/scheduler code.
   - **Dual-write crash windows**: confirm every place where an external side effect (remote API, subprocess, git push, file write) occurs before a local DB/state commit. These become per-instance `Failpoints`.
   - **Out of scope**: pure parsers, CLI argument formatting, or native GUI rendering.

### Track B: Production-Code Bugfix History Mining
1. Run the bundled bugfix miner (it walks git history until it collects **100 filtered production-code bugfixes**, automatically dropping non-bugfix commits and commits touching zero production source files, and stripping docs/assets/lockfiles/tests from diffs):
   ```sh
   python3 scripts/mine_bugfixes.py --repo <repo_path> --limit 100 --diff-top 25 --format markdown
   ```
   (Use `--since <tag>` when scoping to a recent release cycle, or `--max-scan <N>` to bound deep history walks.)
2. Read the pre-filtered production-code bugfixes and classify each high-signal commit into one bucket:
   - **`Fault`**: needs a concrete injectable fault (e.g., `SQLITE_BUSY`, mid-dual-write crash, packet reorder, half-open blackhole, backward clock jump, transient 500/409).
   - **`Oracle`**: needs an always-on invariant check (e.g., monotonic revision/cursor, Read-Your-Writes, At-Most-Once, zero-dial `AuthFailed`, no orphan resources, DB integrity).
   - **`Chaos Op`**: needs a specific concurrent operation sequence in the randomized workload.
   - **`Skip`**: purely cosmetic, one-off typo, or outside DST boundaries.

## Deliverable (Save Outside Repo)

Resolve the external persistent directory first (`python3 scripts/verify_dst.py --repo <repo_path> state-paths --mkdir`). Read `<persistent_dir>/exclusions.json` if present as evidence (only honor an exclusion if its justification still holds against current source).

Synthesize Tracks A and B into a single concise blueprint (1–2 pages max) saved to `<persistent_dir>/blueprint.md` containing:
1. **Detected language(s) & target core modules** (and explicit non-DST boundaries).
2. **Required Seam Refactors** (exact file paths for Clock, IdGen/Rng, fail-closed Exec, Network/Storage, global-static removals).
3. **Priority Dual-Write Failpoints** (exact crash windows + expected recovery behavior + sibling write endpoints sharing the same boundary).
4. **Top Historical Bugs -> Mapped Faults, Oracles & Chaos Ops** (citing commit SHAs).
5. **Recommended Wave 1–4 plan** ready to hand directly to `dst-build`.
