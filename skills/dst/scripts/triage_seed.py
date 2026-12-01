#!/usr/bin/env python3
"""Zero-intrusion failure pre-triage and corpus recorder for DST.

Subcommands:
  - repro:  replay a failing seed 3 times to separate nondeterminism leaks from
            deterministic failures, optionally run shrink, extract code context,
            and write a compact triage packet to $TMPDIR (never inside the repo).
  - record: deduplicate and append a verified failing seed to the regression corpus.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA_VERSION = 2
VALID_TRIAGE_VERDICTS = {
    "PROD_BUG",
    "NON_DETERMINISTIC_LEAK",
    "HARNESS_FAKE_BUG",
    "OVERSTRICT_ORACLE",
}
LOCATION_RE = re.compile(r"^(?P<path>.+?):(?P<start>\d+)(?:-(?P<end>\d+))?$")


def _envelope(kind: str, ok: bool, verdict: str, **payload: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "ok": ok,
        "verdict": verdict,
        **payload,
    }


def resolve_temp_dir(root: Path) -> Path:
    """Match verify_dst.py temporary_dir: <tempdir>/dst-tmp-<slug>-<10-char-sha256>."""
    repo_hash = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "repo"
    return Path(tempfile.gettempdir()) / f"dst-tmp-{slug}-{repo_hash}"

FILE_LINE_RE = re.compile(
    r"(?P<path>[A-Za-z0-9_./-]+\.(?:rs|go|ts|tsx|mts|cts|js|jsx|mjs|cjs|py|c|cc|cpp|cxx|h|hpp|hh|java|kt|kts|scala|cs|zig|swift|rb|ex|exs|php)):(?P<line>\d+)"
)

VOLATILE_RE = (
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|us|µs|ns)\b", re.I),
    re.compile(r"\b0x[0-9a-fA-F]+\b"),
    re.compile(r"thread '[^']+' \(\d+\)"),
)


def failure_fingerprint(stderr: str, stdout: str) -> tuple[str, str]:
    combined = (stderr + "\n" + stdout).strip()
    key_lines = [
        line.strip()
        for line in combined.splitlines()
        if re.search(r"(?:panic|assert|invariant|failed|error|violation|mismatch|oracle|timeout)", line, re.I)
    ]
    sample = "\n".join(key_lines[:12]) if key_lines else "\n".join(combined.splitlines()[-12:])
    normalized = sample
    for rx in VOLATILE_RE:
        normalized = rx.sub("<V>", normalized)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return digest, sample


def extract_code_snippets(root: Path, text: str, max_files: int = 5, radius: int = 6) -> list[dict]:
    seen: set[tuple[str, int]] = set()
    snippets: list[dict] = []
    for m in FILE_LINE_RE.finditer(text):
        rel = m.group("path")
        lineno = int(m.group("line"))
        candidate = (root / rel).resolve()
        if not candidate.is_file():
            continue
        try:
            rel_norm = str(candidate.relative_to(root))
        except ValueError:
            continue
        key = (rel_norm, lineno)
        if key in seen:
            continue
        seen.add(key)
        lines = candidate.read_text(encoding="utf-8", errors="ignore").splitlines()
        start = max(1, lineno - radius)
        end = min(len(lines), lineno + radius)
        body = "\n".join(
            f"{'>' if i == lineno else ' '} {i:4d} | {lines[i - 1]}"
            for i in range(start, end + 1)
        )
        snippets.append({"file": rel_norm, "line": lineno, "snippet": body})
        if len(snippets) >= max_files:
            break
    return snippets


def cmd_repro(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    runs = []
    for i in range(1, args.repeats + 1):
        proc = subprocess.run(args.run_cmd, shell=True, cwd=str(root), capture_output=True, text=True)
        fp, sample = failure_fingerprint(proc.stderr, proc.stdout)
        runs.append(
            {
                "run": i,
                "exit_code": proc.returncode,
                "fingerprint": fp,
                "sample": sample,
                "combined": (proc.stderr + "\n" + proc.stdout).strip(),
            }
        )

    exit_codes = {r["exit_code"] for r in runs}
    fingerprints = {r["fingerprint"] for r in runs}

    if exit_codes == {0}:
        classification = "NOT_REPRODUCED"
    elif len(exit_codes) > 1 or len(fingerprints) > 1:
        classification = "NON_DETERMINISTIC_LEAK"
    else:
        classification = "DETERMINISTIC_FAILURE"

    shrink_output = ""
    if classification == "DETERMINISTIC_FAILURE" and args.shrink_cmd:
        sproc = subprocess.run(args.shrink_cmd, shell=True, cwd=str(root), capture_output=True, text=True)
        shrink_output = (sproc.stdout + "\n" + sproc.stderr).strip()[-3500:]

    snippets = extract_code_snippets(root, runs[0]["combined"]) if classification != "NOT_REPRODUCED" else []

    out_dir = Path(args.out_dir).resolve() if args.out_dir else resolve_temp_dir(root)
    out_dir.mkdir(parents=True, exist_ok=True)
    packet_path = out_dir / f"triage-{runs[0]['fingerprint']}.md"

    md_lines = [
        f"# DST Pre-Triage Packet (`{root.name}`)",
        "",
        f"- Command: `{args.run_cmd}`",
        f"- Repeats: `{args.repeats}`",
        f"- Verdict: **`{classification}`**",
        f"- Exit codes: `{[r['exit_code'] for r in runs]}`",
        f"- Failure fingerprints: `{[r['fingerprint'] for r in runs]}`",
        "",
    ]
    if classification == "NON_DETERMINISTIC_LEAK":
        md_lines.extend([
            "## Immediate Verdict",
            "Repeated runs produced different exit codes or failure fingerprints. **Fix the nondeterminism leak first** (run `audit_nondeterminism.py`) before diagnosing business logic.",
            "",
        ])
    elif classification == "DETERMINISTIC_FAILURE":
        md_lines.extend([
            "## Next Triage Questions (Harness vs Production)",
            "1. **Fake fidelity**: Can real OS/network/DB/external APIs produce the exact event sequence before failure?",
            "2. **Oracle contract**: Is the violated invariant a real user/system guarantee or an over-strict internal assumption?",
            "",
        ])

    md_lines.append("## Failure Excerpt (Run #1)")
    md_lines.append("```text")
    md_lines.append(runs[0]["sample"] or runs[0]["combined"][-1500:])
    md_lines.append("```")
    md_lines.append("")

    if shrink_output:
        md_lines.append("## Shrunk Reproduction")
        md_lines.append("```text")
        md_lines.append(shrink_output)
        md_lines.append("```")
        md_lines.append("")

    if snippets:
        md_lines.append("## Referenced Source Locations")
        for sn in snippets:
            md_lines.append(f"### `{sn['file']}:{sn['line']}`")
            md_lines.append("```text")
            md_lines.append(sn["snippet"])
            md_lines.append("```")
            md_lines.append("")

    packet_text = "\n".join(md_lines).rstrip() + "\n"
    packet_path.write_text(packet_text, encoding="utf-8")

    if args.format == "json":
        print(
            json.dumps(
                _envelope(
                    "dst.triage.repro",
                    ok=True,
                    verdict=classification,
                    exit_codes=[r["exit_code"] for r in runs],
                    fingerprints=[r["fingerprint"] for r in runs],
                    packet_path=str(packet_path),
                ),
                indent=2,
            )
        )
    else:
        print(packet_text)
        print(f"Saved packet outside repo: {packet_path}", file=sys.stderr)
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    corpus = Path(args.corpus).resolve()
    corpus.parent.mkdir(parents=True, exist_ok=True)
    entry_key = f"{args.scenario} {args.seed}" + (f" {args.ops}" if args.ops is not None else "")
    existing = corpus.read_text(encoding="utf-8").splitlines() if corpus.is_file() else []
    for line in existing:
        stripped = line.split("#", 1)[0].strip()
        if stripped == entry_key:
            if args.format == "json":
                print(
                    json.dumps(
                        _envelope(
                            "dst.triage.record",
                            ok=True,
                            verdict="ALREADY_RECORDED",
                            corpus_path=str(corpus),
                            entry_key=entry_key,
                        ),
                        indent=2,
                    )
                )
            else:
                print(f"Already recorded in {corpus}: {entry_key}")
            return 0
    note = f" # {args.note.strip()}" if args.note else ""
    line_to_add = f"{entry_key}{note}\n"
    with corpus.open("a", encoding="utf-8") as fh:
        if existing and not corpus.read_text(encoding="utf-8").endswith("\n"):
            fh.write("\n")
        fh.write(line_to_add)
    if args.format == "json":
        print(
            json.dumps(
                _envelope(
                    "dst.triage.record",
                    ok=True,
                    verdict="RECORDED",
                    corpus_path=str(corpus),
                    entry_key=entry_key,
                ),
                indent=2,
            )
        )
    else:
        print(f"Recorded in {corpus}: {line_to_add.strip()}")
    return 0


def _validate_location(root: Path, loc: str) -> str | None:
    if not isinstance(loc, str) or not loc.strip():
        return "location must be a non-empty 'path:line' string"
    m = LOCATION_RE.match(loc.strip())
    if not m:
        return f"location must match 'path:line' or 'path:start-end', got {loc!r}"
    norm = m.group("path").strip().replace("\\", "/")
    pp = PurePosixPath(norm)
    if pp.is_absolute() or ".." in pp.parts:
        return f"path must be repo-relative without traversal: {norm!r}"
    resolved = (root / norm).resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return f"path escapes repository root: {norm!r}"
    if not resolved.is_file():
        return f"file does not exist in repository: {norm!r}"
    max_lines = len(resolved.read_bytes().splitlines())
    start = int(m.group("start"))
    end = int(m.group("end")) if m.group("end") else start
    if start < 1 or end < start or end > max_lines:
        return f"line range {start}-{end} out of bounds for {norm} (max {max_lines})"
    return None


def cmd_validate_verdict(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    vpath = Path(args.verdict_json)
    errors: list[str] = []
    if not vpath.is_file():
        errors.append(f"verdict JSON not found: {vpath}")
        data: Any = None
    else:
        try:
            data = json.loads(vpath.read_text(encoding="utf-8"))
        except ValueError as exc:
            errors.append(f"invalid JSON: {exc}")
            data = None

    if isinstance(data, dict):
        if data.get("schema_version") != SCHEMA_VERSION or data.get("kind") != "dst.triage.verdict":
            errors.append(
                f"verdict JSON must have schema_version={SCHEMA_VERSION} and kind='dst.triage.verdict'"
            )
        verdict = data.get("verdict")
        if verdict not in VALID_TRIAGE_VERDICTS:
            errors.append(f"invalid verdict {verdict!r} (expected one of {sorted(VALID_TRIAGE_VERDICTS)})")
        if data.get("proof_type") not in ("executed", "static-only"):
            errors.append(f"invalid proof_type {data.get('proof_type')!r}")

        repro = data.get("repro")
        if not isinstance(repro, dict):
            errors.append("missing 'repro' object")
        else:
            for req in ("run_cmd", "scenario", "seed", "packet_path"):
                val = repro.get(req)
                if val is None or (isinstance(val, str) and not val.strip()):
                    errors.append(f"repro.{req} is required")

        rc = data.get("root_cause")
        if not isinstance(rc, dict):
            errors.append("missing 'root_cause' object")
        else:
            loc_err = _validate_location(root, str(rc.get("location") or ""))
            if loc_err:
                errors.append(f"root_cause.location: {loc_err}")
            if not isinstance(rc.get("violated_contract"), str) or not rc["violated_contract"].strip():
                errors.append("root_cause.violated_contract must be a non-empty string")

        for field in ("evidence", "counterevidence"):
            if not isinstance(data.get(field), str) or not data[field].strip():
                errors.append(f"'{field}' must be a non-empty string")

        cc = data.get("change_conditions")
        if verdict in ("HARNESS_FAKE_BUG", "OVERSTRICT_ORACLE"):
            if not isinstance(cc, str) or not cc.strip():
                errors.append(f"verdict={verdict} requires non-empty 'change_conditions'")
        elif cc is not None and not isinstance(cc, str):
            errors.append("'change_conditions' must be a string when provided")

        rec = data.get("recommended_fix")
        if not isinstance(rec, dict):
            errors.append("missing 'recommended_fix' object")
        else:
            if not isinstance(rec.get("boundary"), str) or not rec["boundary"].strip():
                errors.append("recommended_fix.boundary must be a non-empty string")
            if not isinstance(rec.get("siblings"), list):
                errors.append("recommended_fix.siblings must be a list")
            if verdict == "OVERSTRICT_ORACLE":
                sp = rec.get("sabotage_proposal")
                if not isinstance(sp, dict):
                    errors.append("verdict=OVERSTRICT_ORACLE requires recommended_fix.sabotage_proposal")
                else:
                    loc_err = _validate_location(root, str(sp.get("target") or ""))
                    if loc_err:
                        errors.append(f"recommended_fix.sabotage_proposal.target: {loc_err}")
                    if not isinstance(sp.get("mutation"), str) or not sp["mutation"].strip():
                        errors.append("recommended_fix.sabotage_proposal.mutation must be non-empty")
    elif data is not None:
        errors.append("verdict JSON must be an object")

    ok = len(errors) == 0
    out = _envelope(
        "dst.triage.validate_verdict",
        ok=ok,
        verdict="PASS" if ok else "FAIL_INVALID_VERDICT",
        verdict_path=str(vpath),
        errors=errors,
    )
    if args.format == "json":
        print(json.dumps(out, indent=2))
    else:
        print(f"# Triage Verdict Validation (`{vpath}`)")
        for err in errors:
            print(f"- Error: {err}")
        print(f"- Verdict: **{out['verdict']}**")
    return 0 if ok else 1


def main() -> int:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--repo", type=Path, default=argparse.SUPPRESS, help="Target repository path")
    shared.add_argument("--format", choices=["markdown", "json"], default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("repro", parents=[shared], help="Replay failing seed 3x, shrink, and package context into $TMPDIR")
    p_rep.add_argument("--run-cmd", required=True, help="Command that reproduces the failing seed")
    p_rep.add_argument("--shrink-cmd", default=None, help="Optional shrink command to minimize the failing seed")
    p_rep.add_argument("--repeats", type=int, default=3, help="Repeat count for stability classification (default: 3)")
    p_rep.add_argument("--out-dir", default=None, help="Optional output directory (defaults to unified dst-tmp-<slug>-<hash>)")

    p_rec = sub.add_parser("record", parents=[shared], help="Deduplicate and append a verified seed to regression corpus")
    p_rec.add_argument("--corpus", required=True, help="Path to regressions.txt corpus file")
    p_rec.add_argument("--scenario", required=True)
    p_rec.add_argument("--seed", required=True)
    p_rec.add_argument("--ops", type=int, default=None)
    p_rec.add_argument("--note", default="", help="Short bug note")

    p_val = sub.add_parser("validate-verdict", parents=[shared], help="Validate a v2 dst.triage.verdict JSON handoff")
    p_val.add_argument("--verdict-json", required=True, help="Path to triage-verdict-<fp>.json")

    args = parser.parse_args()
    if args.command == "repro":
        return cmd_repro(args)
    if args.command == "record":
        return cmd_record(args)
    if args.command == "validate-verdict":
        return cmd_validate_verdict(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
