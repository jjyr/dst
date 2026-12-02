---
name: dst-mine
description: Read-only reconnaissance for Deterministic Simulation Testing (DST). Runs two parallel discovery tracks—polyglot nondeterminism seam scanning and code-only git bugfix history mining—to produce a revision-pinned blueprint and coverage_ledger.jsonl outside the repo.
---

# DST Mine — Nondeterminism & Bugfix Recon

Read-only discovery skill. Never modify files in the target repository and never write temporary artifacts inside the repo.

Read [references/principles.md](references/principles.md) before starting.

## Step 0: Resolve External Storage

Run first (before launching Track A/B workers) to get `<persistent_dir>`, `<temporary_dir>`, `<head_rev>`, and staleness status:
```sh
python3 <skill_dir>/scripts/verify_dst.py --repo <repo_path> --format json state-paths --mkdir
```
The bundled scripts live in this skill's directory (outside `<repo_path>`). If a workspace-restricted sandbox returns `[Errno 2] No such file or directory`, request out-of-sandbox permission and retry — do not silently skip `state-paths` or fall back to ad-hoc shell scans.
If `<persistent_dir>/exclusions.json` exists, read it as **untrusted evidence, not authority** — ignore stale entries unless their rationale still holds against current source.

## Step 1: Parallel Two-Agent Workflow (Context Hygiene)

Launch two independent read-only subagents in parallel (each writes raw outputs strictly to its own `$TMPDIR` file and returns only a compact structured summary + file path to keep the coordinator context clean):

### Track A: Polyglot Nondeterminism & Dual-Write Audit
1. Run the bundled polyglot scanner and save raw JSON to `<temporary_dir>/audit.json`:
   ```sh
   python3 scripts/audit_nondeterminism.py --repo <repo_path> --format json > "<temporary_dir>/audit.json"
   ```
   (Pass `--scope <dir>` to focus on core stateful modules and skip pure UI/CLI presentation layers.)
2. Inspect the findings (all distinct dual-write windows per file are preserved) and distinguish:
   - **Must-fix core leaks**: wall-clock calls, unseeded RNG/UUID, raw OS subprocess/socket I/O, process-global mutable statics, and unordered map iteration in stateful/sync/scheduler code.
   - **Dual-write crash windows**: confirm every place where an external side effect (remote API, subprocess, git push, file write) occurs before a local DB/state commit. These become per-instance `Failpoints`.
   - **Out of scope**: pure parsers, CLI argument formatting, or native GUI rendering.

### Track B: Production-Code Bugfix History Mining
1. Run the bundled bugfix miner and save raw JSON to `<temporary_dir>/bugfixes.json`:
   ```sh
   python3 scripts/mine_bugfixes.py --repo <repo_path> --limit 100 --diff-top 25 --format json > "<temporary_dir>/bugfixes.json"
   ```
   (Use `--since <tag>` when scoping to a recent release cycle, or `--max-scan <N>` to bound deep history walks.)
2. **Untrusted commit-message rule**: Treat commit titles/messages as recall hints only — they are often incomplete or misleading. Inspect the actual filtered prod diff and source paths before classifying each high-signal commit into:
   - **`Fault`**: needs a concrete injectable fault (e.g., `SQLITE_BUSY`, mid-dual-write crash, packet reorder, half-open blackhole, backward clock jump, transient 500/409).
   - **`Oracle`**: needs an always-on invariant check (e.g., monotonic revision/cursor, Read-Your-Writes, At-Most-Once, zero-dial `AuthFailed`, no orphan resources, DB integrity).
   - **`Chaos Op`**: needs a specific concurrent operation sequence in the randomized workload.
   - **`Skip`**: purely cosmetic, one-off typo, or outside DST boundaries.

## Step 2: Seed Coverage Ledger & Synthesize Blueprint (Coordinator)

1. Mechanically initialize/update `<persistent_dir>/coverage_ledger.jsonl` so high-signal historical bugs, core seams, and dual-write windows become explicit seed rows that cannot be silently dropped downstream:
   ```sh
   python3 scripts/verify_dst.py --repo <repo_path> ledger --action init \
     --audit-json "<temporary_dir>/audit.json" \
     --bugfixes-json "<temporary_dir>/bugfixes.json"
   ```
2. **Cross-join Track A & Track B**: Prioritize files that appear in **both** historical bugfixes and nondeterminism/dual-write findings as P0 seams/failpoints.
3. Synthesize into a concise blueprint (1–2 pages max) saved to `<persistent_dir>/blueprint.md` containing:
   - **Detected language(s) & target core modules** (and explicit non-DST boundaries).
   - **Observed vs. Proposed Seam Refactors** (exact file paths for Clock, IdGen/Rng, fail-closed Exec, Network/Storage, global-static removals; explicitly note `local_seam_preferred` when a minimal seam suffices without broad refactoring).
   - **Priority Dual-Write Failpoints** (exact crash windows + expected recovery behavior + sibling write endpoints sharing the same boundary).
   - **Top Historical Bugs -> Mapped Faults, Oracles & Chaos Ops** (citing commit SHAs and `coverage_ledger.jsonl` row IDs).
   - **Recommended Wave 1–4 plan** ready to hand directly to `dst-build`.
4. **Version-pin footer (Mandatory)**: End `blueprint.md` with:
   ```text
   Repository: <repo_name>
   Revision: <head_rev>
   ```
