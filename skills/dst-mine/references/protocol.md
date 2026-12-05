# DST Protocol Data Specification (`schema_version: 2`)

All DST scripts, subagents, and simulation harnesses share a single v2 data protocol. Every machine-readable JSON output uses the same envelope and every external artifact lives under the same two-tier external storage layout.

## 1. Unified External Storage Layout

Resolved via `python3 scripts/verify_dst.py --repo <repo> --format json state-paths --mkdir` (and shared identically by `scripts/triage_seed.py`):

- **Hash & slug**: `slug = sanitize(repo.name)`, `hash = sha256(str(repo.resolve()))[:10]`
- **`persistent_dir`**: `<tempdir>/dst-state/<slug>-<hash>/` (or `$DST_STATE_DIR/dst/<slug>-<hash>/`)
  - `blueprint.md` — version-pinned with `Repository: <name>` and `Revision: <head_rev>`
  - `coverage_ledger.jsonl` — unified seed/feedback closure ledger
  - `exclusions.json` — `dst.exclusions` v2 document managed via `verify_dst.py exclusions`
- **`temporary_dir`**: `<tempdir>/dst-tmp-<slug>-<hash>/`
  - `audit.json`, `bugfixes.json`, `dst-report.json`
  - `gate-*.json`, `reviewer-<id>.json`, `verify-report.md`, `sabotage-*.patch`
  - `triage-<fp>.md`, `triage-verdict-<fp>.json`

## 2. Unified CLI JSON Envelope

Every `--format json` output from `audit_nondeterminism.py`, `mine_bugfixes.py`, `verify_dst.py`, and `triage_seed.py` starts with:

```json
{
  "schema_version": 2,
  "kind": "<canonical_kind>",
  "ok": true,
  "verdict": "<UPPER_SNAKE_CASE>"
}
```

| Script / Subcommand | `kind` | `verdict` values |
| :--- | :--- | :--- |
| `audit_nondeterminism.py` | `dst.audit` | `PASS`, `FAIL_STRICT_CATEGORIES` |
| `mine_bugfixes.py` | `dst.bugfixes` | `PASS` |
| `verify_dst.py state-paths` | `dst.state_paths` | `PASS` |
| `verify_dst.py preflight` | `dst.gate.preflight` | `READY`, `BLOCKED` |
| `verify_dst.py imports` | `dst.gate.imports` | `PASS`, `FAIL_LIKELY_THEATER` |
| `verify_dst.py determinism` | `dst.gate.determinism` | `PASS_DETERMINISTIC`, `FAIL_NONDETERMINISTIC` |
| `verify_dst.py telemetry` | `dst.gate.telemetry` | `PASS`, `FAIL` |
| `verify_dst.py sabotage` | `dst.gate.sabotage` | `PASS_BUG_CAUGHT`, `FAIL_THEATER_MUTATION_MISSED`, `FAIL_UNEXPECTED_FAILURE_MODE`, `ERROR_SABOTAGE_*` |
| `verify_dst.py ledger --action init\|close\|check` | `dst.ledger.init` / `close` / `check` | `PASS`, `FAIL_UNCLOSED_ROWS` |
| `verify_dst.py exclusions --action add\|check` | `dst.exclusions.add` / `check` | `PASS`, `FAIL_STALE_OR_MALFORMED` |
| `verify_dst.py reconcile` | `dst.reconcile` | `APPROVED`, `CHANGES_REQUESTED`, `BLOCKED` |
| `triage_seed.py repro` | `dst.triage.repro` | `DETERMINISTIC_FAILURE`, `NON_DETERMINISTIC_LEAK`, `NOT_REPRODUCED` |
| `triage_seed.py record` | `dst.triage.record` | `RECORDED`, `ALREADY_RECORDED` |
| `triage_seed.py validate-verdict` | `dst.triage.validate_verdict` | `PASS`, `FAIL_INVALID_VERDICT` |

`verify_dst.py` and `triage_seed.py` accept `--repo` and `--format` either before or after the subcommand.

**Script path & sandbox note**: All bundled scripts live under `<skill_dir>/scripts/*.py` (outside the target `<repo>` workspace). Under a workspace-restricted sandbox, invoking a script outside `<repo>` may fail with `[Errno 2] No such file or directory` rather than `Permission denied`. Resolve the absolute skill script path and retry with out-of-sandbox permission — never silently degrade to manual shell scans or skip `state-paths` / `preflight` / `reconcile`.

## 3. Canonical Input & State Schemas

### 3.1 Simulation Telemetry Report (`dst-report.json` / `.jsonl`)

Strictly schema-validated and checked by `verify_dst.py telemetry --report-json <path>` (exits `2` on any malformed schema or non-integer count; exits `1` on vacuous faults, `never!` hits, missing required suites, or zero required funnel stages):

- **Single run**:
```json
{
  "schema_version": 2,
  "kind": "dst.report",
  "suite": "optional_suite_name",
  "seed": 42,
  "faults": {
    "crash_after_external_write": {"armed": 1, "fired": 1}
  },
  "oracles": {
    "at_most_once": 14
  },
  "funnel": {
    "attempted": 20,
    "committed": 8
  },
  "never": {
    "blocked_command": 0
  }
}
```
- **Swarm batch run**:
```json
{
  "schema_version": 2,
  "kind": "dst.report",
  "suites": ["optional_suite_a", "optional_suite_b"],
  "seeds": [
    {
      "seed": 101,
      "faults": {"crash_after_external_write": {"armed": 1, "fired": 1}},
      "oracles": {"at_most_once": 14},
      "funnel": {"attempted": 20, "committed": 8},
      "never": {"blocked_command": 0}
    }
  ]
}
```
- **Optional fields & multi-suite JSONL**:
  - `funnel` (optional): `{ "<project_stage_name>": <non-negative int> }` aggregated across all seeds/records; checked via `--require-funnel-nonzero <stage>`.
  - `suite` / `suites` (optional): suite name(s) emitted in single/batch JSON or multi-suite JSONL (every JSONL line MUST strictly carry `schema_version: 2`, `kind: "dst.report"`, and canonical `faults` / `oracles` / `never` objects — no legacy/alternate schemas); checked via `--require-suite <name>` and `--min-suites <N>`.

### 3.2 Coverage Ledger (`coverage_ledger.jsonl`)

Every row has uniform 10-char hex IDs (`dw-<10hex>`, `seam-<10hex>`, `bug-<10hex>`, `fb-<10hex>`) and the same base fields:
- `row_id`, `kind` (`dual_write | seam | bugfix | feedback`), `source_ref`, `summary`, `gap_types` (`[]`), `primitives` (`[]`), `anchored_rev`, `status` (`open | covered | not_applicable | deferred`), `coverage_ref`, `reason`.
- Kind-specific metadata: `category` (`seam`), `prod_files` & `signals` (`bugfix`), `source_kind` & `boundary` & `invariant` (`feedback`).

### 3.3 Exclusions (`exclusions.json`)

Managed via `verify_dst.py exclusions --action add|check`:

```json
{
  "schema_version": 2,
  "kind": "dst.exclusions",
  "entries": [
    {
      "id": "ui-renderer-clock",
      "file": "src/ui/render.rs",
      "file_sha256": "<sha256>",
      "anchored_rev": "<head_rev>",
      "reason": "Pure GUI frame timing outside stateful simulation boundary"
    }
  ]
}
```

### 3.4 Independent Reviewer Output (`reviewer-<id>.json`)

Mechanically validated by `verify_dst.py reconcile`:

```json
{
  "schema_version": 2,
  "kind": "dst.reviewer",
  "reviewer": "reviewer-wiring",
  "pass": 1,
  "dimensions_covered": ["wiring"],
  "verdict": "PASS | FAIL",
  "proof_type": "read-only | executed",
  "commands_run": ["..."],
  "reviewed_files": ["exact/repo/relative/path"],
  "findings": [
    {
      "severity": "blocking | advisory",
      "title": "...",
      "location": "path:line",
      "evidence": "concrete source/command proof",
      "counterevidence": "strongest alternative explanation checked",
      "change_conditions": "required for blocking: evidence that would flip this finding",
      "remediation": "concrete fix"
    }
  ],
  "sabotage_proposals": [
    {
      "dimension": "wiring | oracle",
      "target": "path:line",
      "mutation": "1-2 line production mutation description",
      "expected_pattern": "optional regex matching expected Oracle error"
    }
  ],
  "resolved_questions": [
    {"question": "...", "reason_ruled_out": "source-backed explanation"}
  ]
}
```

### 3.5 Triage Verdict Handoff (`triage-verdict-<fp>.json`)

Written by `dst-triage` to `<temporary_dir>/triage-verdict-<fp>.json`, validated via `triage_seed.py validate-verdict`, and consumed by `dst-fix`:

```json
{
  "schema_version": 2,
  "kind": "dst.triage.verdict",
  "verdict": "PROD_BUG | NON_DETERMINISTIC_LEAK | HARNESS_FAKE_BUG | OVERSTRICT_ORACLE",
  "proof_type": "executed | static-only",
  "repro": {
    "run_cmd": "...",
    "scenario": "chaos",
    "seed": 42,
    "ops": 60,
    "packet_path": "<temporary_dir>/triage-<fp>.md",
    "shrunk_ops": ["..."]
  },
  "root_cause": {
    "location": "path:line",
    "violated_contract": "..."
  },
  "evidence": "...",
  "counterevidence": "...",
  "change_conditions": "mandatory for HARNESS_FAKE_BUG / OVERSTRICT_ORACLE",
  "recommended_fix": {
    "boundary": "...",
    "siblings": ["..."],
    "sabotage_proposal": {
      "target": "path:line",
      "mutation": "...",
      "expected_pattern": "..."
    }
  }
}
```
