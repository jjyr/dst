---
name: dst
description: Orchestrate Deterministic Simulation Testing (DST) across polyglot repositories (Rust, Go, TypeScript/JS, Python, C/C++, Java, Kotlin, Scala, C#, Zig, Swift, Ruby, Elixir, PHP) without intruding on repo config. Routes to specialized sub-skills and subagents for nondeterminism & bugfix mining (dst-mine), wave-based implementation (dst-build), dynamically sized read-only adversarial verification with mechanical reconciliation (dst-verify), and failing-seed harness-vs-prod triage (dst-triage).
---

# DST — Deterministic Simulation Testing Orchestrator

Use this entry skill when the user wants to adopt, retrofit, audit, or debug **Deterministic Simulation Testing (DST)** on any codebase.

Read [references/principles.md](references/principles.md) first.

## Sub-Skill Routing

Choose the smallest sub-skill that fits the user's request, or run the full 4-stage pipeline for end-to-end DST adoption:

1. **Discover seams & historical bugs** -> Invoke **`dst-mine`** (read-only, 2 parallel research subagents -> version-pinned `blueprint.md` + `coverage_ledger.jsonl`).
2. **Build or expand DST harness** -> Invoke **`dst-build`** (wave-based write agent closing `coverage_ledger.jsonl` rows).
3. **Audit whether DST drives real logic (not theater)** -> Invoke **`dst-verify`** (mechanically sized via `preflight` into Tier S/M/L fresh read-only independent reviewer(s) + centralized worktree `sabotage` + `reconcile` finalizer; NEVER the builder).
4. **Diagnose a failing seed (Harness vs Business Bug)** -> Invoke **`dst-triage`** (3x stability check, shrink, contract verdict with `change_conditions`, corpus lock-in).

## Full End-to-End Pipeline

When the user asks to design and build DST from scratch (or retrofit an existing project):

1. **Stage 1 (`dst-mine`)**: Launch two parallel read-only subagents with exclusive `$TMPDIR` output paths:
   - Subagent A runs `scripts/audit_nondeterminism.py --repo <repo> --format json` and audits OS boundaries & all dual-write crash windows.
   - Subagent B runs `scripts/mine_bugfixes.py --repo <repo> --limit 100 --format json` and classifies historical bugs into `Fault`, `Oracle`, or `Chaos Op` (trusting actual prod diffs over commit messages).
   - Coordinator seeds `<persistent_dir>/coverage_ledger.jsonl` via `verify_dst.py ledger --action init`, cross-joins Track A + Track B hotspots, and writes a revision-pinned 1–2 page `blueprint.md`.
2. **Stage 2 (`dst-build`)**: Execute Wave 1 -> Wave 4 strictly in order. Never skip the Wave 1 same-seed double-run digest guard, and close each row in `coverage_ledger.jsonl` (`covered`, `not_applicable`, or `deferred`).
3. **Stage 3 (`dst-verify`)**: Run `verify_dst.py preflight` to compute dynamic reviewer allocation (Tier S: 1, Tier M: 2–3, Tier L: `N` subsystem shards + 1 global oracle), launch strictly read-only independent reviewer(s), execute `imports`/`determinism`/`telemetry`/isolated worktree `sabotage` centrally, and certify via `verify_dst.py reconcile`. Any `CHANGES_REQUESTED` loops back to `dst-build`.
4. **Stage 4 (`dst-triage`)**: Whenever a chaos/soak seed fails, run `dst-triage` (fanning out 1 worker per distinct failing seed when multiple fail) to classify `NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, `OVERSTRICT_ORACLE`, or `PROD_BUG`, fix cleanly, and lock verified bugs into `corpus/regressions.txt`.

## Non-Negotiable Rules

- **Zero intrusion (two-tier external storage)**: Never create `.dst.json`, temporary blueprints, or triage packets inside the target repository. Use `scripts/verify_dst.py --repo <repo> state-paths --mkdir` for version-pinned persistent artifacts (`blueprint.md`, `coverage_ledger.jsonl`, `exclusions.json`) in `~/.local/state/dst/<repo>-<hash>/` and disposable worker/probe artifacts in `$TMPDIR`.
- **Zero-bias & read-only isolation**: Never let the authoring agent self-certify `dst-verify`, never leak builder justifications into reviewer briefs, and never let parallel reviewers mutate the shared working tree concurrently.
- **No silent degradation**: If independent subagent spawning is unavailable, never silently self-audit and return `APPROVED`; surface `BLOCKED` or explicit `SELF_AUDIT_ONLY`.
- **Mechanical honesty**: Use the 4 bundled Python scripts (`scripts/*.py`) — including `preflight`, `ledger`, isolated `sabotage --worktree --build-cmd`, and `reconcile` — rather than eyeballing scans, digests, telemetry, or final verdicts.
