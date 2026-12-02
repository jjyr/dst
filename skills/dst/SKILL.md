---
name: dst
description: Orchestrate Deterministic Simulation Testing (DST) across polyglot repositories (Rust, Go, TypeScript/JS, Python, C/C++, Java, Kotlin, Scala, C#, Zig, Swift, Ruby, Elixir, PHP) without intruding on repo config. Routes to specialized sub-skills and subagents for nondeterminism & bugfix mining (dst-mine), wave-based implementation (dst-build), dynamically sized read-only adversarial verification with mechanical reconciliation (dst-verify), read-only failing-seed triage (dst-triage), contract-verified minimal remediation (dst-fix), and bug-to-swarm generalization from external review/incidents (dst-feedback).
---

# DST — Deterministic Simulation Testing Orchestrator

Use this entry skill when the user wants to adopt, retrofit, audit, debug, or remediate **Deterministic Simulation Testing (DST)** on any codebase.

Read [references/principles.md](references/principles.md) first.

## Sub-Skill Routing

Choose the smallest sub-skill that fits the user's request, or run the full pipeline for end-to-end DST adoption:

1. **Discover seams & historical bugs** -> Invoke **`dst-mine`** (read-only, 2 parallel research subagents -> version-pinned `blueprint.md` + `coverage_ledger.jsonl`).
2. **Build or expand DST harness** -> Invoke **`dst-build`** (wave-based write agent closing `coverage_ledger.jsonl` rows).
3. **Audit whether DST drives real logic (not theater)** -> Invoke **`dst-verify`** (mechanically sized via `preflight` into Tier S/M/L fresh read-only independent reviewer(s) + centralized worktree `sabotage` + `reconcile` finalizer; NEVER the builder).
4. **Diagnose a failing seed (Harness vs Business Bug)** -> Invoke **`dst-triage`** (strictly read-only; 3x stability check, shrink, contract verdict with `change_conditions`, parallel-safe across multiple seeds).
5. **Implement & verify a fix for a triaged failure** -> Invoke **`dst-fix`** (Patch Contract, minimal repository-native fix, anti-weakening sabotage check, ordered verification + fresh chaos batch, `corpus/regressions.txt` lock-in).
6. **Generalize an external review/incident/user bug into random-seed DST** -> Invoke **`dst-feedback`** (gap analysis -> reusable `Fault` / `Chaos Op` / `Oracle` primitives -> fixed regression with sabotage red-green proof -> Wave 4 random-seed Swarm integration so seeds naturally combine error paths).

## Full End-to-End Pipeline

When the user asks to design and build DST from scratch (or retrofit an existing project):

1. **Stage 1 (`dst-mine`)**: Launch two parallel read-only subagents with exclusive `$TMPDIR` output paths:
   - Subagent A runs `scripts/audit_nondeterminism.py --repo <repo> --format json` and audits OS boundaries & all dual-write crash windows.
   - Subagent B runs `scripts/mine_bugfixes.py --repo <repo> --limit 100 --format json` and classifies historical bugs into `Fault`, `Oracle`, or `Chaos Op` (trusting actual prod diffs over commit messages).
   - Coordinator seeds `<persistent_dir>/coverage_ledger.jsonl` via `verify_dst.py ledger --action init`, cross-joins Track A + Track B hotspots, and writes a revision-pinned 1–2 page `blueprint.md`.
2. **Stage 2 (`dst-build`)**: Execute Wave 1 -> Wave 4 strictly in order. Never skip the Wave 1 same-seed double-run digest guard, and close each row in `coverage_ledger.jsonl` (`covered`, `not_applicable`, or `deferred`).
3. **Stage 3 (`dst-verify`) + Bounded Harness Repair Loop**:
   - Run `verify_dst.py preflight` to compute dynamic reviewer allocation (Tier S: 1, Tier M: 2–3, Tier L: `N` subsystem shards + 1 global oracle), launch strictly read-only independent reviewer(s), execute `imports`/`determinism`/`telemetry`/isolated worktree `sabotage` centrally, and certify via `verify_dst.py reconcile`.
   - If `reconcile` returns **`CHANGES_REQUESTED`**: automatically loop back to **`dst-build`** to resolve ONLY the deduplicated `blocking` findings, then re-run `dst-verify` (using `--scope-mode incremental` when edits are localized). **Cap at 2 repair-and-reverify rounds**; if blocking issues remain after round 2 (or if a round makes no progress), stop and report `BLOCKED` with the exact unresolved findings.
4. **Stage 4 (`dst-triage`, Read-Only Diagnosis)**: Whenever a chaos/soak seed fails, run strictly read-only **`dst-triage`** (fanning out 1 read-only worker per distinct failing seed when multiple fail) to classify `NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, `OVERSTRICT_ORACLE`, or `PROD_BUG` with concrete evidence, `change_conditions`, and recommended fix boundaries.
5. **Stage 5 (`dst-fix`, Tiered Remediation)**:
   - **Harness-side verdicts** (`NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, and `OVERSTRICT_ORACLE` with mandatory sabotage anti-weakening verification): may invoke **`dst-fix`** directly (serialized one failure at a time) during an active build/soak pipeline.
   - **Confirmed production bugs (`PROD_BUG`)**: **present the triage report and recommended Patch Contract to the user first**, and wait for explicit approval before invoking `dst-fix` (unless the user explicitly requested automatic production fixes upfront). Serialize `dst-fix` edits one bug at a time and lock every confirmed `PROD_BUG` seed into `corpus/regressions.txt`.
6. **Stage 6 (`dst-feedback`, Continuous Bug-to-Swarm Generalization)**: External code review defects, production incidents, and user bug reports can enter here directly — generalize the bug into reusable `Fault`, `Chaos Op`, and `Oracle` primitives, wire them into the random-seed Swarm loop (with `sabotage` red-green proof and batch `telemetry` verification), and route any newly uncovered failing seeds back through `dst-triage` -> `dst-fix`.

## Non-Negotiable Rules

- **Artifact storage**. Never create `.dst.json`, temporary blueprints, or triage packets inside the target repository, and never write under `~/.local` by default. Use `scripts/verify_dst.py --repo <repo> state-paths --mkdir` for version-pinned reusable artifacts (`blueprint.md`, `coverage_ledger.jsonl`, `exclusions.json`) in `<tempdir>/dst-state/<repo>-<hash>/` (override via `DST_STATE_DIR` for custom durable storage) and disposable worker/probe artifacts in `<tempdir>/dst-tmp-<repo>-<hash>/`.
- **Zero-bias & read-only isolation**: Never let the authoring agent self-certify `dst-verify`, never leak builder justifications into reviewer briefs, and never let parallel `dst-verify` or `dst-triage` workers mutate the shared working tree concurrently.
- **Gated remediation & bounded loops**: Keep `dst-triage` strictly read-only, cap automated `dst-verify` -> `dst-build` repair cycles at 2 rounds, and never silently auto-patch `PROD_BUG` production logic without user approval.
- **No silent degradation**: If independent subagent spawning is unavailable, never silently self-audit and return `APPROVED`; surface `BLOCKED` or explicit `SELF_AUDIT_ONLY`.
- **Mechanical honesty & sandbox boundary**: Use the 4 bundled Python scripts (`<skill_dir>/scripts/*.py`) — including `state-paths`, `preflight`, `ledger`, isolated `sabotage --worktree --build-cmd`, and `reconcile` — rather than eyeballing scans, digests, telemetry, or final verdicts. Because these scripts live in the skill directory (outside the target workspace), a workspace-restricted sandbox may report `[Errno 2] No such file or directory` instead of `Permission denied` when running them; **always retry with out-of-sandbox permission on the absolute skill script path** (or stop as `BLOCKED` if denied) — never silently degrade to manual `find`/`grep` or skip `state-paths` / `preflight` / `reconcile`.
- **Hard pre-dispatch gate (including `/swarm`)**: In `dst-verify`, Step 0 (`state-paths` + `preflight`) is a mandatory blocking gate that the coordinator MUST finish before dispatching any reviewer worker, even when combined with fast fan-out orchestrators such as `/swarm`.
