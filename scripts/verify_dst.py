#!/usr/bin/env python3
"""Zero-intrusion mechanical verifier for Deterministic Simulation Testing harnesses.

Prevents "simulated theater" via four subcommands:
  - imports:     prove sim_dir genuinely imports/calls production packages
  - determinism: run the same seed twice and verify byte-identical digests/output
  - telemetry:   enforce 0 vacuous faults (armed>0 && fired==0) and 0 never! hits
  - sabotage:    assert a temporary prod-code mutation makes DST fail, then ALWAYS revert it
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE_EXTS = {".rs", ".go", ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".py"}

# Volatile timing/duration tokens stripped when comparing stdout if no structured digest is provided
VOLATILE_PATTERNS = (
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|us|µs|ns|secs?|mins?)\b", re.I),
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b"),
    re.compile(r"pid[=:]\s*\d+", re.I),
)


def _discover_prod_packages(root: Path, sim_dir: Path, prod_dirs: list[str] | None) -> list[str]:
    """Infer production package/crate names across Rust/Go/TS/Python without repo config."""
    names: set[str] = set()
    sim_resolved = sim_dir.resolve()

    if prod_dirs:
        for d in prod_dirs:
            p = (root / d).resolve()
            if p == sim_resolved:
                continue
            names.add(p.name)
            names.add(p.name.replace("-", "_"))
            cargo = p / "Cargo.toml"
            if cargo.is_file():
                m = re.search(r'^\s*name\s*=\s*"([^"]+)"', cargo.read_text(errors="ignore"), re.M)
                if m:
                    names.add(m.group(1))
                    names.add(m.group(1).replace("-", "_"))
        return sorted(names)

    # Auto-detect Rust workspace crates
    for cargo in root.glob("crates/*/Cargo.toml"):
        if cargo.parent.resolve() == sim_resolved:
            continue
        m = re.search(r'^\s*name\s*=\s*"([^"]+)"', cargo.read_text(errors="ignore"), re.M)
        if m:
            names.add(m.group(1))
            names.add(m.group(1).replace("-", "_"))

    # Auto-detect Go module & top-level packages
    go_mod = root / "go.mod"
    if go_mod.is_file():
        m = re.search(r"^\s*module\s+(\S+)", go_mod.read_text(errors="ignore"), re.M)
        if m:
            mod = m.group(1)
            for sub in ("pkg", "internal", "cmd", "server", "core", "engine"):
                if (root / sub).is_dir() and (root / sub).resolve() != sim_resolved:
                    names.add(f"{mod}/{sub}")

    # Auto-detect TS/Python packages
    for sub in ("src", "packages", "lib", "app", "core", "server"):
        p = root / sub
        if p.is_dir() and p.resolve() != sim_resolved:
            names.add(sub)
            for child in p.iterdir():
                if child.is_dir() and child.resolve() != sim_resolved and not child.name.startswith("."):
                    names.add(child.name)
                    names.add(child.name.replace("-", "_"))

    return sorted(names)


def cmd_imports(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    sim_dir = (root / args.sim_dir).resolve()
    if not sim_dir.is_dir():
        print(f"Error: sim directory not found: {sim_dir}", file=sys.stderr)
        return 2

    prod_pkgs = _discover_prod_packages(root, sim_dir, args.prod_dir)
    if not prod_pkgs:
        print("Error: could not infer production packages; pass --prod-dir", file=sys.stderr)
        return 2

    escaped = [re.escape(p) for p in prod_pkgs]
    pkg_re = re.compile(r"(?:^|[^A-Za-z0-9_])(" + "|".join(escaped) + r")(?:::|/|\.|\"|'|\b)")

    sim_files = 0
    sim_lines = 0
    matched_packages: dict[str, int] = {}
    files_with_prod_refs = 0

    for path in sorted(sim_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SOURCE_EXTS:
            continue
        sim_files += 1
        text = path.read_text(encoding="utf-8", errors="ignore")
        sim_lines += len(text.splitlines())
        file_hits = set()
        for m in pkg_re.finditer(text):
            pkg = m.group(1)
            matched_packages[pkg] = matched_packages.get(pkg, 0) + 1
            file_hits.add(pkg)
        if file_hits:
            files_with_prod_refs += 1

    # Collapse hyphen/underscore aliases for readable summary
    canonical_hits: dict[str, int] = {}
    for pkg, count in matched_packages.items():
        key = pkg.replace("_", "-")
        canonical_hits[key] = canonical_hits.get(key, 0) + count

    result = {
        "sim_dir": str(sim_dir.relative_to(root)),
        "sim_source_files": sim_files,
        "sim_source_lines": sim_lines,
        "files_referencing_prod": files_with_prod_refs,
        "prod_packages_referenced": dict(sorted(canonical_hits.items(), key=lambda kv: -kv[1])),
        "verdict": "PASS" if len(canonical_hits) >= args.min_prod_packages else "FAIL_LIKELY_THEATER",
    }

    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"# DST Real-Logic Import Audit (`{result['sim_dir']}`)")
        print(f"- Sim source files: `{sim_files}` (`{sim_lines}` lines)")
        print(f"- Files referencing production packages: `{files_with_prod_refs}/{sim_files}`")
        print(f"- Distinct production packages referenced: `{len(canonical_hits)}` (min required: `{args.min_prod_packages}`)")
        for pkg, count in list(result["prod_packages_referenced"].items())[:20]:
            print(f"  - `{pkg}`: {count} references")
        print(f"- Verdict: **{result['verdict']}**")

    return 0 if result["verdict"] == "PASS" else 1


def _normalize_output(text: str) -> str:
    cleaned = text
    for rx in VOLATILE_PATTERNS:
        cleaned = rx.sub("<VOLATILE>", cleaned)
    return cleaned


def _strip_volatile_json(obj):
    if isinstance(obj, dict):
        return {
            k: _strip_volatile_json(v)
            for k, v in sorted(obj.items())
            if not re.search(r"(?:elapsed|duration|wall|started_at|finished_at|timestamp_utc|pid)", k, re.I)
        }
    if isinstance(obj, list):
        return [_strip_volatile_json(x) for x in obj]
    return obj


def cmd_determinism(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    with tempfile.TemporaryDirectory(prefix="dst-det-") as tmp:
        tmp_path = Path(tmp)
        runs: list[dict] = []
        for idx in (1, 2):
            report_path = tmp_path / f"run-{idx}.json"
            cmd = args.run_cmd.replace("{report}", str(report_path))
            proc = subprocess.run(cmd, shell=True, cwd=str(root), capture_output=True, text=True)
            if proc.returncode != 0:
                print(f"Determinism run #{idx} failed with exit code {proc.returncode}:", file=sys.stderr)
                print(proc.stderr[-2000:] or proc.stdout[-2000:], file=sys.stderr)
                return 1
            if report_path.is_file():
                payload = _strip_volatile_json(json.loads(report_path.read_text(encoding="utf-8")))
                canonical = json.dumps(payload, sort_keys=True)
                source = "report-json"
            else:
                canonical = _normalize_output(proc.stdout)
                source = "normalized-stdout"
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            runs.append({"run": idx, "source": source, "digest": digest, "canonical": canonical})

        same = runs[0]["digest"] == runs[1]["digest"]
        summary = {
            "verdict": "PASS_DETERMINISTIC" if same else "FAIL_NONDETERMINISTIC",
            "source": runs[0]["source"],
            "run1_digest": runs[0]["digest"],
            "run2_digest": runs[1]["digest"],
        }
        if args.format == "json":
            print(json.dumps(summary, indent=2))
        else:
            print(f"# Determinism Double-Run Check")
            print(f"- Comparison source: `{summary['source']}`")
            print(f"- Run 1 SHA-256: `{summary['run1_digest'][:16]}`")
            print(f"- Run 2 SHA-256: `{summary['run2_digest'][:16]}`")
            print(f"- Verdict: **{summary['verdict']}**")
            if not same:
                lines1 = runs[0]["canonical"].splitlines()
                lines2 = runs[1]["canonical"].splitlines()
                for i, (a, b) in enumerate(zip(lines1, lines2), start=1):
                    if a != b:
                        print(f"- First divergence at line {i}:\n  - run1: `{a[:160]}`\n  - run2: `{b[:160]}`")
                        break
        return 0 if same else 1


def cmd_telemetry(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.report_json).read_text(encoding="utf-8"))
    vacuous: list[dict] = []
    never_hits: list[dict] = []

    # Support flexible JSON report shapes (dict or list of fault records)
    def walk(node, path=""):
        if isinstance(node, dict):
            if "armed" in node and "fired" in node and isinstance(node["armed"], int) and isinstance(node["fired"], int):
                if node["armed"] > 0 and node["fired"] == 0:
                    vacuous.append({"name": node.get("name") or path, "armed": node["armed"], "fired": 0})
            for k, v in node.items():
                kl = k.lower()
                if ("never" in kl or "blocked_command" in kl) and isinstance(v, int) and v > 0:
                    never_hits.append({"name": f"{path}.{k}".lstrip("."), "count": v})
                elif ("never" in kl) and isinstance(v, dict):
                    for nk, nv in v.items():
                        if isinstance(nv, int) and nv > 0:
                            never_hits.append({"name": nk, "count": nv})
                else:
                    walk(v, f"{path}.{k}".lstrip("."))
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                walk(item, f"{path}[{idx}]")

    walk(data)
    ok = not vacuous and not never_hits
    result = {
        "verdict": "PASS" if ok else "FAIL",
        "vacuous_faults": vacuous,
        "never_gate_violations": never_hits,
    }
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print("# DST Honesty Telemetry Check")
        print(f"- Vacuous faults (armed > 0 && fired == 0): `{len(vacuous)}`")
        for v in vacuous:
            print(f"  - `{v['name']}` (armed={v['armed']}, fired=0)")
        print(f"- Negative (`never!`) gate violations: `{len(never_hits)}`")
        for n in never_hits:
            print(f"  - `{n['name']}` (count={n['count']})")
        print(f"- Verdict: **{result['verdict']}**")
    return 0 if ok else 1


def cmd_sabotage(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    diff_files = subprocess.run(
        ["git", "-C", str(root), "diff", "--name-only"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    modified = [f.strip() for f in diff_files if f.strip()]
    if not modified:
        print("Error: no unstaged production mutation found in `git diff`. Apply a 1-line sabotage mutation first.", file=sys.stderr)
        return 2

    if args.sim_dir:
        sim_prefix = args.sim_dir.strip("/") + "/"
        if all(f.startswith(sim_prefix) for f in modified):
            print("Error: sabotage mutation only modified files inside sim_dir; mutate real production code instead.", file=sys.stderr)
            return 2

    try:
        proc = subprocess.run(args.run_cmd, shell=True, cwd=str(root), capture_output=True, text=True)
        caught = proc.returncode != 0
    finally:
        # Always restore sabotaged files so no broken probe can ever be left behind
        subprocess.run(["git", "-C", str(root), "checkout", "--", *modified], check=True)

    result = {
        "mutated_files": modified,
        "reverted": True,
        "sim_exit_code": proc.returncode,
        "verdict": "PASS_BUG_CAUGHT" if caught else "FAIL_THEATER_MUTATION_MISSED",
    }
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print("# Sabotage / Mutation Probe")
        print(f"- Mutated production files: {', '.join(f'`{f}`' for f in modified)}")
        print(f"- Reverted cleanly: `true`")
        print(f"- DST exit code under mutation: `{proc.returncode}` (non-zero expected)")
        print(f"- Verdict: **{result['verdict']}**")
    return 0 if caught else 1


def resolve_external_paths(root: Path) -> dict[str, str]:
    """Return zero-intrusion persistent and temporary directories strictly outside target repo."""
    repo_hash = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "repo"
    state_base = os.environ.get("DST_STATE_DIR") or os.environ.get("XDG_STATE_HOME")
    persistent_root = Path(state_base) / "dst" if state_base else Path.home() / ".local" / "state" / "dst"
    persistent_dir = persistent_root / f"{slug}-{repo_hash}"
    temp_dir = Path(tempfile.gettempdir()) / f"dst-tmp-{slug}-{repo_hash}"
    return {
        "repo": str(root.resolve()),
        "persistent_dir": str(persistent_dir),
        "blueprint_path": str(persistent_dir / "blueprint.md"),
        "exclusions_path": str(persistent_dir / "exclusions.json"),
        "temporary_dir": str(temp_dir),
    }


def cmd_state_paths(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    paths = resolve_external_paths(root)
    if args.mkdir:
        Path(paths["persistent_dir"]).mkdir(parents=True, exist_ok=True)
        Path(paths["temporary_dir"]).mkdir(parents=True, exist_ok=True)
    if args.format == "json":
        print(json.dumps(paths, indent=2))
    else:
        print(f"# External DST Storage (`{root.name}`)")
        print(f"- Persistent dir (reusable blueprint/exclusions): `{paths['persistent_dir']}`")
        print(f"- Blueprint path: `{paths['blueprint_path']}`")
        print(f"- Exclusions path: `{paths['exclusions_path']}`")
        print(f"- Temporary dir (disposable reports/probes): `{paths['temporary_dir']}`")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sub = parser.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("state-paths", help="Print external persistent & temporary storage paths outside target repo")
    p_st.add_argument("--mkdir", action="store_true", help="Create the external directories if missing")

    p_imp = sub.add_parser("imports", help="Verify sim_dir genuinely imports/calls production packages")
    p_imp.add_argument("--sim-dir", required=True, help="Relative path to simulation harness directory")
    p_imp.add_argument("--prod-dir", action="append", help="Optional explicit production package directories")
    p_imp.add_argument("--min-prod-packages", type=int, default=1, help="Minimum distinct production packages referenced")

    p_det = sub.add_parser("determinism", help="Run same seed twice and verify byte-identical digest/output")
    p_det.add_argument("--run-cmd", required=True, help="Shell command for one fixed seed (optional {report} placeholder)")

    p_tel = sub.add_parser("telemetry", help="Validate Armed-vs-Fired and never! gates from a JSON report")
    p_tel.add_argument("--report-json", required=True, help="Path to simulation JSON report")

    p_sab = sub.add_parser("sabotage", help="Run DST against current unstaged prod mutation, expect FAIL, and auto-revert")
    p_sab.add_argument("--run-cmd", required=True, help="DST command expected to fail under mutation")
    p_sab.add_argument("--sim-dir", default=None, help="Optional sim directory to reject sim-only mutations")

    args = parser.parse_args()
    if args.command == "state-paths":
        return cmd_state_paths(args)
    if args.command == "imports":
        return cmd_imports(args)
    if args.command == "determinism":
        return cmd_determinism(args)
    if args.command == "telemetry":
        return cmd_telemetry(args)
    if args.command == "sabotage":
        return cmd_sabotage(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
