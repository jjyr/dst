---
name: dst
description: Orchestrate Deterministic Simulation Testing (DST) across any Rust, Go, TypeScript, or Python repository without intruding on repo config. Routes to specialized sub-skills and subagents for nondeterminism & bugfix mining (dst-mine), wave-based implementation (dst-build), independent anti-theater verification (dst-verify), and failing-seed harness-vs-prod triage (dst-triage).
---

# DST — Deterministic Simulation Testing Orchestrator

Use this entry skill when the user wants to adopt, retrofit, audit, or debug **Deterministic Simulation Testing (DST)** on any codebase.

Read [references/principles.md](references/principles.md) first.

## Sub-Skill Routing

Choose the smallest sub-skill that fits the user's request, or run the full 4-stage pipeline for end-to-end DST adoption:

1. **Discover seams & historical bugs** -> Invoke **`dst-mine`** (read-only, 2 parallel research subagents).
2. **Build or expand DST harness** -> Invoke **`dst-build`** (wave-based write agent).
3. **Audit whether DST drives real logic (not theater)** -> Invoke **`dst-verify`** (**MUST** run in a fresh independent reviewer subagent, never the builder).
4. **Diagnose a failing seed (Harness vs Business Bug)** -> Invoke **`dst-triage`** (3x stability check, shrink, contract verdict, corpus lock-in).

## Full End-to-End Pipeline

When the user asks to design and build DST from scratch (or retrofit an existing project):

1. **Stage 1 (`dst-mine`)**: Launch two parallel read-only subagents:
   - Subagent A runs `scripts/audit_nondeterminism.py --repo <repo>` and audits OS boundaries & dual-write crash windows.
   - Subagent B runs `scripts/mine_bugfixes.py --repo <repo> --limit 100` (walks history until 100 filtered production-code bugfixes are collected) and classifies historical bugs into `Fault`, `Oracle`, or `Chaos Op`.
   - Merge into a 1–2 page blueprint saved outside the repo in `$TMPDIR/dst-<repo>/blueprint.md`.
2. **Stage 2 (`dst-build`)**: Execute Wave 1 -> Wave 4 strictly in order. Never skip the Wave 1 same-seed double-run digest guard.
3. **Stage 3 (`dst-verify`)**: Spawn **three parallel independent adversarial reviewer subagents** (Real-Logic Wiring Auditor, Fault Injection Depth Auditor, and State & Oracle Depth Auditor) backed by `scripts/verify_dst.py` (`imports`, `determinism`, `telemetry`, and auto-reverted `sabotage` probes). Any `FAIL` loops back to `dst-build`.
4. **Stage 4 (`dst-triage`)**: Whenever a chaos/soak seed fails, run `dst-triage` to classify `NON_DETERMINISTIC_LEAK`, `HARNESS_FAKE_BUG`, `OVERSTRICT_ORACLE`, or `PROD_BUG`, fix cleanly, and lock verified bugs into `corpus/regressions.txt`.

## Non-Negotiable Rules

- **Zero intrusion (two-tier external storage)**: Never create `.dst.json`, temporary blueprints, or triage packets inside the target repository. Use `scripts/verify_dst.py --repo <repo> state-paths --mkdir` to keep persistent reusable artifacts (`blueprint.md`, `exclusions.json`) in `~/.local/state/dst/<repo>-<hash>/` and disposable run/probe artifacts in `$TMPDIR`.
- **Zero-bias independent verification**: Never let the authoring agent self-certify `dst-verify`, and never leak builder justifications into the 3 reviewer subagent briefs.
- **Executed proof over static opinion**: `dst-verify` cannot grant `APPROVED` unless mechanical gates (`imports`, `determinism`, `telemetry`, `sabotage`) were actually executed.
- **Mechanical honesty**: Use the 4 bundled Python scripts (`scripts/*.py`) rather than eyeballing scans, double-run digests, telemetry counts, or sabotage rollbacks.
