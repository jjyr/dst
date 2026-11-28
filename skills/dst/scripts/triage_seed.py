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
from pathlib import Path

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

    repo_hash = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:8]
    out_dir = Path(tempfile.gettempdir()) / f"dst-triage-{repo_hash}"
    out_dir.mkdir(parents=True, exist_ok=True)
    packet_path = out_dir / f"triage-{runs[0]['fingerprint']}.md"

    md_lines = [
        f"# DST Pre-Triage Packet (`{root.name}`)",
        "",
        f"- Command: `{args.run_cmd}`",
        f"- Repeats: `{args.repeats}`",
        f"- Classification: **`{classification}`**",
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
                {
                    "classification": classification,
                    "exit_codes": [r["exit_code"] for r in runs],
                    "fingerprints": [r["fingerprint"] for r in runs],
                    "packet_path": str(packet_path),
                },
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
            print(f"Already recorded in {corpus}: {entry_key}")
            return 0
    note = f" # {args.note.strip()}" if args.note else ""
    line_to_add = f"{entry_key}{note}\n"
    with corpus.open("a", encoding="utf-8") as fh:
        if existing and not corpus.read_text(encoding="utf-8").endswith("\n"):
            fh.write("\n")
        fh.write(line_to_add)
    print(f"Recorded in {corpus}: {line_to_add.strip()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sub = parser.add_subparsers(dest="command", required=True)

    p_rep = sub.add_parser("repro", help="Replay failing seed 3x, shrink, and package context into $TMPDIR")
    p_rep.add_argument("--run-cmd", required=True, help="Command that reproduces the failing seed")
    p_rep.add_argument("--shrink-cmd", default=None, help="Optional shrink command to minimize the failing seed")
    p_rep.add_argument("--repeats", type=int, default=3, help="Repeat count for stability classification (default: 3)")

    p_rec = sub.add_parser("record", help="Deduplicate and append a verified seed to regression corpus")
    p_rec.add_argument("--corpus", required=True, help="Path to regressions.txt corpus file")
    p_rec.add_argument("--scenario", required=True)
    p_rec.add_argument("--seed", required=True)
    p_rec.add_argument("--ops", type=int, default=None)
    p_rec.add_argument("--note", default="", help="Short bug note")

    args = parser.parse_args()
    if args.command == "repro":
        return cmd_repro(args)
    if args.command == "record":
        return cmd_record(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
