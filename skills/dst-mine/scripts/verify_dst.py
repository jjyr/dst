#!/usr/bin/env python3
"""Zero-intrusion mechanical verifier for Deterministic Simulation Testing harnesses.

Prevents "simulated theater" and enforces mechanical audit contracts via subcommands:
  - state-paths: print external persistent/temporary dirs + version-drift staleness checks
  - preflight:   verify environment/baseline and compute dynamic reviewer tier (S/M/L)
  - imports:     prove sim_dir genuinely imports/calls production packages
  - determinism: run the same seed twice and verify byte-identical digests/output
  - telemetry:   enforce 0 vacuous faults (armed>0 && fired==0) and 0 never! hits
  - sabotage:    assert a prod-code mutation compiles and makes DST fail (worktree or auto-revert)
  - ledger:      initialize or verify explicit closure of coverage_ledger.jsonl seed rows
  - reconcile:   mechanically validate reviewer JSONs, locations, gates, and project final verdict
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
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

SOURCE_EXTS = {
    ".rs", ".go", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs",
    ".py", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh",
    ".java", ".kt", ".kts", ".scala", ".cs", ".zig", ".swift",
    ".rb", ".ex", ".exs", ".php",
}
SCHEMA_VERSION = 2
VALID_DIMENSIONS = ("wiring", "faults", "oracle")
VALID_LEDGER_STATUSES = {"open", "covered", "not_applicable", "deferred"}
FEEDBACK_SOURCES = {"review", "incident", "user_report", "dst_failure"}
VALID_GAP_TYPES = {"seam", "failpoint", "chaos_op", "oracle", "swarm_weight"}
GATE_KINDS = {
    "dst.gate.imports": "imports",
    "dst.gate.determinism": "determinism",
    "dst.gate.telemetry": "telemetry",
    "dst.gate.sabotage": "sabotage",
    "dst.gate.preflight": "preflight",
}


def _envelope(kind: str, ok: bool, verdict: str, **payload: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": kind,
        "ok": ok,
        "verdict": verdict,
        **payload,
    }

# Volatile timing/duration tokens stripped when comparing stdout if no structured digest is provided
VOLATILE_PATTERNS = (
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|us|µs|ns|secs?|mins?)\b", re.I),
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b"),
    re.compile(r"pid[=:]\s*\d+", re.I),
)

FAULT_SEAM_RE = re.compile(
    r"\b(?:failpoint|fault|partition|blackhole|sqlite_busy|ioerr|clock_skew|backward_jump|"
    r"inject_fault|storage_fault|network_fault|dual_write|half_open)\b",
    re.I,
)

LOCATION_RE = re.compile(r"^(?P<path>.+?):(?P<start>\d+)(?:-(?P<end>\d+))?$")


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=check,
    )


def _git_head_rev(root: Path) -> str | None:
    proc = _git(root, "rev-parse", "HEAD", check=False)
    if proc.returncode != 0:
        return None
    rev = proc.stdout.strip()
    return rev or None


def _git_dirty_files(root: Path) -> list[str] | None:
    proc = _git(root, "status", "--porcelain", check=False)
    if proc.returncode != 0:
        return None
    dirty: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) >= 4:
            dirty.append(line[3:].strip())
    return dirty


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _discover_prod_packages(root: Path, sim_dir: Path, prod_dirs: list[str] | None) -> list[str]:
    """Infer production package/crate/module names across 14 languages without repo config."""
    names: set[str] = set()
    sim_resolved = sim_dir.resolve()

    def _add_alias(name: str) -> None:
        cleaned = name.strip()
        if not cleaned:
            return
        names.add(cleaned)
        if "-" in cleaned:
            names.add(cleaned.replace("-", "_"))

    if prod_dirs:
        for d in prod_dirs:
            p = (root / d).resolve()
            if p == sim_resolved:
                continue
            _add_alias(p.name)
            cargo = p / "Cargo.toml"
            if cargo.is_file():
                m = re.search(r'^\s*name\s*=\s*"([^"]+)"', cargo.read_text(errors="ignore"), re.M)
                if m:
                    _add_alias(m.group(1))
            for csproj in p.glob("*.csproj"):
                _add_alias(csproj.stem)
                txt = csproj.read_text(errors="ignore")
                for tag in ("AssemblyName", "RootNamespace"):
                    tm = re.search(rf"<{tag}>([^<]+)</{tag}>", txt)
                    if tm:
                        _add_alias(tm.group(1))
        return sorted(names)

    # Auto-detect Rust workspace crates (and root Cargo.toml)
    for cargo in [root / "Cargo.toml", *root.glob("crates/*/Cargo.toml")]:
        if not cargo.is_file() or cargo.parent.resolve() == sim_resolved:
            continue
        m = re.search(r'^\s*name\s*=\s*"([^"]+)"', cargo.read_text(errors="ignore"), re.M)
        if m:
            _add_alias(m.group(1))

    # Auto-detect Go module & top-level packages
    go_mod = root / "go.mod"
    if go_mod.is_file():
        m = re.search(r"^\s*module\s+(\S+)", go_mod.read_text(errors="ignore"), re.M)
        if m:
            mod = m.group(1)
            for sub in ("pkg", "internal", "cmd", "server", "core", "engine"):
                if (root / sub).is_dir() and (root / sub).resolve() != sim_resolved:
                    names.add(f"{mod}/{sub}")

    # Auto-detect JVM (Java/Kotlin/Scala) package prefixes under src/main/*
    for jvm_root in (
        root / "src" / "main" / "java",
        root / "src" / "main" / "kotlin",
        root / "src" / "main" / "scala",
    ):
        if jvm_root.is_dir() and jvm_root.resolve() != sim_resolved:
            for src_file in sorted(jvm_root.rglob("*"))[:80]:
                if src_file.is_file() and src_file.suffix in {".java", ".kt", ".scala"}:
                    pm = re.search(r"^\s*package\s+([A-Za-z_][\w.]*)", src_file.read_text(errors="ignore"), re.M)
                    if pm:
                        names.add(pm.group(1))
                        parts = pm.group(1).split(".")
                        if len(parts) >= 2:
                            names.add(".".join(parts[:2]))

    # Auto-detect C# .csproj assemblies/namespaces
    for csproj in root.rglob("*.csproj"):
        if csproj.parent.resolve() == sim_resolved or sim_resolved in csproj.resolve().parents:
            continue
        _add_alias(csproj.stem)
        txt = csproj.read_text(errors="ignore")
        for tag in ("AssemblyName", "RootNamespace"):
            tm = re.search(rf"<{tag}>([^<]+)</{tag}>", txt)
            if tm:
                _add_alias(tm.group(1))

    # Auto-detect Swift Package.swift targets under Sources/
    sources_dir = root / "Sources"
    if (root / "Package.swift").is_file() and sources_dir.is_dir():
        for child in sources_dir.iterdir():
            if child.is_dir() and child.resolve() != sim_resolved and not child.name.startswith("."):
                _add_alias(child.name)

    # Auto-detect Elixir lib/<app> and mix.exs modules
    mix_exs = root / "mix.exs"
    if mix_exs.is_file():
        for ex_file in sorted((root / "lib").rglob("*.ex"))[:50] if (root / "lib").is_dir() else []:
            if sim_resolved in ex_file.resolve().parents:
                continue
            mm = re.search(r"^\s*defmodule\s+([A-Z][\w.]*)", ex_file.read_text(errors="ignore"), re.M)
            if mm:
                names.add(mm.group(1).split(".")[0])

    # Auto-detect PHP PSR-4 namespaces from composer.json
    composer = root / "composer.json"
    if composer.is_file():
        try:
            cdata = json.loads(composer.read_text(encoding="utf-8", errors="ignore"))
            for ns in (cdata.get("autoload") or {}).get("psr-4", {}):
                clean_ns = ns.strip("\\")
                if clean_ns:
                    names.add(clean_ns)
        except (ValueError, AttributeError):
            pass

    # Auto-detect C/C++, Zig, TS, Python, Ruby common source trees & headers/modules
    for sub in ("src", "include", "packages", "lib", "app", "core", "server", "engine"):
        p = root / sub
        if p.is_dir() and p.resolve() != sim_resolved:
            names.add(sub)
            for child in p.iterdir():
                if child.resolve() == sim_resolved or child.name.startswith("."):
                    continue
                if child.is_dir():
                    _add_alias(child.name)
                elif child.is_file() and child.suffix in {".zig", ".h", ".hpp", ".hh", ".rb"}:
                    _add_alias(child.stem)

    return sorted(names)


def _scan_sim_imports(
    root: Path,
    sim_dir: Path,
    prod_dirs: list[str] | None,
    min_prod_packages: int = 1,
) -> dict[str, Any]:
    prod_pkgs = _discover_prod_packages(root, sim_dir, prod_dirs)
    escaped = [re.escape(p) for p in prod_pkgs]
    pkg_re = (
        re.compile(r"(?:^|[^A-Za-z0-9_])(" + "|".join(escaped) + r")(?:::|/|\.|\"|'|\b)")
        if escaped
        else None
    )

    sim_files = 0
    sim_lines = 0
    matched_packages: dict[str, int] = {}
    files_with_prod_refs = 0
    fault_seam_hits = 0
    sim_subdirs: set[str] = set()

    for path in sorted(sim_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SOURCE_EXTS:
            continue
        sim_files += 1
        rel_in_sim = path.relative_to(sim_dir)
        if len(rel_in_sim.parts) > 1:
            sim_subdirs.add(rel_in_sim.parts[0])
        text = path.read_text(encoding="utf-8", errors="ignore")
        sim_lines += len(text.splitlines())
        fault_seam_hits += len(FAULT_SEAM_RE.findall(text))
        if pkg_re is not None:
            file_hits = set()
            for m in pkg_re.finditer(text):
                pkg = m.group(1)
                matched_packages[pkg] = matched_packages.get(pkg, 0) + 1
                file_hits.add(pkg)
            if file_hits:
                files_with_prod_refs += 1

    canonical_hits: dict[str, int] = {}
    for pkg, count in matched_packages.items():
        key = pkg.replace("_", "-")
        canonical_hits[key] = canonical_hits.get(key, 0) + count

    verdict = "PASS" if len(canonical_hits) >= min_prod_packages else "FAIL_LIKELY_THEATER"
    return _envelope(
        "dst.gate.imports",
        ok=verdict == "PASS",
        verdict=verdict,
        sim_dir=str(sim_dir.relative_to(root)),
        sim_source_files=sim_files,
        sim_source_lines=sim_lines,
        sim_subdirs=sorted(sim_subdirs),
        fault_seam_hits=fault_seam_hits,
        files_referencing_prod=files_with_prod_refs,
        prod_packages_discovered=len(prod_pkgs),
        prod_packages_referenced=dict(sorted(canonical_hits.items(), key=lambda kv: -kv[1])),
    )


def cmd_imports(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    sim_dir = (root / args.sim_dir).resolve()
    if not sim_dir.is_dir():
        print(f"Error: sim directory not found: {sim_dir}", file=sys.stderr)
        return 2

    result = _scan_sim_imports(root, sim_dir, args.prod_dir, args.min_prod_packages)
    if result["prod_packages_discovered"] == 0:
        print("Error: could not infer production packages; pass --prod-dir", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"# DST Real-Logic Import Audit (`{result['sim_dir']}`)")
        print(f"- Sim source files: `{result['sim_source_files']}` (`{result['sim_source_lines']}` lines)")
        print(
            f"- Files referencing production packages: `{result['files_referencing_prod']}/{result['sim_source_files']}`"
        )
        print(
            f"- Distinct production packages referenced: `{len(result['prod_packages_referenced'])}` "
            f"(min required: `{args.min_prod_packages}`)"
        )
        for pkg, count in list(result["prod_packages_referenced"].items())[:20]:
            print(f"  - `{pkg}`: {count} references")
        print(f"- Verdict: **{result['verdict']}**")

    return 0 if result["verdict"] == "PASS" else 1


def _normalize_output(text: str) -> str:
    cleaned = text
    for rx in VOLATILE_PATTERNS:
        cleaned = rx.sub("<VOLATILE>", cleaned)
    return cleaned


def _strip_volatile_json(obj: Any) -> Any:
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
        runs: list[dict[str, Any]] = []
        for idx in (1, 2):
            report_path = tmp_path / f"run-{idx}.json"
            cmd = args.run_cmd.replace("{report}", str(report_path))
            try:
                proc = subprocess.run(
                    cmd,
                    shell=True,
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=args.timeout,
                )
            except subprocess.TimeoutExpired:
                print(f"Determinism run #{idx} timed out after {args.timeout}s", file=sys.stderr)
                return 1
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
        summary = _envelope(
            "dst.gate.determinism",
            ok=same,
            verdict="PASS_DETERMINISTIC" if same else "FAIL_NONDETERMINISTIC",
            source=runs[0]["source"],
            run1_digest=runs[0]["digest"],
            run2_digest=runs[1]["digest"],
        )
        if args.format == "json":
            print(json.dumps(summary, indent=2))
        else:
            print("# Determinism Double-Run Check")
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


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_seed_telemetry(
    node: Any,
    label: str,
) -> tuple[dict[str, dict[str, int]], dict[str, int], list[dict[str, Any]]]:
    """Strictly parse canonical v2 telemetry counters from a single seed/run object."""
    if not isinstance(node, dict):
        raise ValueError(f"{label}: expected JSON object")

    faults: dict[str, dict[str, int]] = {}
    faults_raw = node.get("faults", {})
    if not isinstance(faults_raw, dict):
        raise ValueError(f"{label}.faults must be an object mapping fault_name -> {{armed, fired}}")
    for fname, counts in faults_raw.items():
        if not isinstance(fname, str) or not fname.strip():
            raise ValueError(f"{label}.faults keys must be non-empty strings")
        if (
            not isinstance(counts, dict)
            or not _is_strict_int(counts.get("armed"))
            or not _is_strict_int(counts.get("fired"))
            or counts["armed"] < 0
            or counts["fired"] < 0
        ):
            raise ValueError(
                f"{label}.faults[{fname!r}] must be {{'armed': <int>=0, 'fired': <int>=0}}"
            )
        faults[fname] = {"armed": counts["armed"], "fired": counts["fired"]}

    oracles: dict[str, int] = {}
    oracles_raw = node.get("oracles", {})
    if not isinstance(oracles_raw, dict):
        raise ValueError(f"{label}.oracles must be an object mapping oracle_name -> non-negative int")
    for oname, cnt in oracles_raw.items():
        if not isinstance(oname, str) or not oname.strip():
            raise ValueError(f"{label}.oracles keys must be non-empty strings")
        if not _is_strict_int(cnt) or cnt < 0:
            raise ValueError(f"{label}.oracles[{oname!r}] must be a non-negative integer")
        oracles[oname] = cnt

    never_hits: list[dict[str, Any]] = []
    never_raw = node.get("never", {})
    if not isinstance(never_raw, dict):
        raise ValueError(f"{label}.never must be an object mapping gate_name -> non-negative int")
    for nname, cnt in never_raw.items():
        if not isinstance(nname, str) or not nname.strip():
            raise ValueError(f"{label}.never keys must be non-empty strings")
        if not _is_strict_int(cnt) or cnt < 0:
            raise ValueError(f"{label}.never[{nname!r}] must be a non-negative integer")
        if cnt > 0:
            never_hits.append({"name": nname, "count": cnt})

    return faults, oracles, never_hits


def _lookup_metric(totals: dict[str, Any], name: str) -> Any | None:
    return totals.get(name)


def _split_csv_args(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or []:
        for item in raw.split(","):
            item = item.strip()
            if item:
                out.append(item)
    return out


def _parse_funnel_counts(obj: Any, ctx: str) -> dict[str, int]:
    funnel = obj.get("funnel")
    if funnel is None:
        return {}
    if not isinstance(funnel, dict):
        raise ValueError(f"{ctx}.funnel must be an object")
    parsed: dict[str, int] = {}
    for k, v in funnel.items():
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f"{ctx}.funnel keys must be non-empty strings")
        if not _is_strict_int(v) or v < 0:
            raise ValueError(f"{ctx}.funnel[{k!r}] must be a non-negative integer")
        parsed[k] = v
    return parsed


def _load_telemetry_docs(report_path: Path) -> list[dict[str, Any]]:
    raw = report_path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError("report file is empty")
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("report JSON must be an object")
        return [parsed]
    except json.JSONDecodeError:
        docs: list[dict[str, Any]] = []
        for idx, line in enumerate(raw.splitlines(), start=1):
            s = line.strip()
            if not s:
                continue
            item = json.loads(s)
            if not isinstance(item, dict):
                raise ValueError(f"JSONL line {idx} must be an object")
            docs.append(item)
        if not docs:
            raise ValueError("report JSONL has no valid JSON objects")
        return docs


def cmd_telemetry(args: argparse.Namespace) -> int:
    try:
        docs = _load_telemetry_docs(Path(args.report_json))
        fault_totals: dict[str, dict[str, int]] = {}
        oracle_totals: dict[str, int] = {}
        funnel_totals: dict[str, int] = {}
        never_hits: list[dict[str, Any]] = []
        co_occurring_by_fault: dict[str, int] = {}
        observed_suites: set[str] = set()
        multi_fault_seeds = 0
        seed_count = 0
        mode = "jsonl" if len(docs) > 1 else "single"

        for doc_idx, data in enumerate(docs):
            doc_ctx = f"doc[{doc_idx}]" if len(docs) > 1 else "report"
            if data.get("schema_version") != SCHEMA_VERSION or data.get("kind") != "dst.report":
                raise ValueError(
                    f"{doc_ctx} must have schema_version={SCHEMA_VERSION} and kind='dst.report'"
                )

            suite_name = data.get("suite")
            if isinstance(suite_name, str) and suite_name.strip():
                observed_suites.add(suite_name.strip())
            suites_field = data.get("suites")
            if isinstance(suites_field, list):
                for s in suites_field:
                    if isinstance(s, str) and s.strip():
                        observed_suites.add(s.strip())
            elif isinstance(suites_field, dict):
                for s in suites_field.keys():
                    if isinstance(s, str) and s.strip():
                        observed_suites.add(s.strip())

            for fk, fv in _parse_funnel_counts(data, doc_ctx).items():
                funnel_totals[fk] = funnel_totals.get(fk, 0) + fv

            if "seeds" in data:
                batch_items = data["seeds"]
                if not isinstance(batch_items, list) or not batch_items:
                    raise ValueError(f"{doc_ctx}.seeds must be a non-empty list")
                if len(docs) == 1:
                    mode = "batch"
                seed_count += len(batch_items)
                for idx, item in enumerate(batch_items):
                    seed_label = item.get("seed", idx) if isinstance(item, dict) else idx
                    s_faults, s_oracles, s_never = _parse_seed_telemetry(item, f"{doc_ctx}.seeds[{idx}]")
                    if isinstance(item, dict):
                        for fk, fv in _parse_funnel_counts(item, f"{doc_ctx}.seeds[{idx}]").items():
                            funnel_totals[fk] = funnel_totals.get(fk, 0) + fv
                    for nh in s_never:
                        never_hits.append({"name": f"seed[{seed_label}].{nh['name']}", "count": nh["count"]})
                    fired_in_seed: list[str] = []
                    for fname, counts in s_faults.items():
                        agg = fault_totals.setdefault(fname, {"armed": 0, "fired": 0})
                        agg["armed"] += counts["armed"]
                        agg["fired"] += counts["fired"]
                        if counts["fired"] > 0:
                            fired_in_seed.append(fname)
                    if len(fired_in_seed) >= 2:
                        multi_fault_seeds += 1
                        for fname in fired_in_seed:
                            co_occurring_by_fault[fname] = co_occurring_by_fault.get(fname, 0) + 1
                    for oname, ocount in s_oracles.items():
                        oracle_totals[oname] = oracle_totals.get(oname, 0) + ocount
            else:
                seed_count += 1
                s_faults, s_oracles, s_never = _parse_seed_telemetry(data, doc_ctx)
                for nh in s_never:
                    prefix = f"{suite_name}." if isinstance(suite_name, str) and suite_name.strip() else ""
                    never_hits.append({"name": f"{prefix}{nh['name']}", "count": nh["count"]})
                fired_names: list[str] = []
                for fname, counts in s_faults.items():
                    agg = fault_totals.setdefault(fname, {"armed": 0, "fired": 0})
                    agg["armed"] += counts["armed"]
                    agg["fired"] += counts["fired"]
                    if counts["fired"] > 0:
                        fired_names.append(fname)
                if len(fired_names) >= 2:
                    multi_fault_seeds += 1
                    for fname in fired_names:
                        co_occurring_by_fault[fname] = co_occurring_by_fault.get(fname, 0) + 1
                for oname, ocount in s_oracles.items():
                    oracle_totals[oname] = oracle_totals.get(oname, 0) + ocount
    except (OSError, ValueError) as exc:
        print(f"Error: invalid dst.report JSON: {exc}", file=sys.stderr)
        return 2

    vacuous = [
        {"name": fname, "armed": counts["armed"], "fired": 0}
        for fname, counts in sorted(fault_totals.items())
        if counts["armed"] > 0 and counts["fired"] == 0
    ]

    required_faults = _split_csv_args(getattr(args, "require_fault", None))
    required_oracles = _split_csv_args(getattr(args, "require_oracle", None))
    required_funnel = _split_csv_args(getattr(args, "require_funnel_nonzero", None))
    required_suites = _split_csv_args(getattr(args, "require_suite", None))
    min_suites = int(getattr(args, "min_suites", 0) or 0)
    min_co_occurring = int(getattr(args, "min_co_occurring", 0) or 0)

    missing_required_faults: list[str] = []
    for rf in required_faults:
        entry = _lookup_metric(fault_totals, rf)
        if not entry or entry.get("fired", 0) <= 0:
            missing_required_faults.append(rf)

    missing_required_oracles: list[str] = []
    for ro in required_oracles:
        cnt = _lookup_metric(oracle_totals, ro)
        if not _is_strict_int(cnt) or cnt <= 0:
            missing_required_oracles.append(ro)

    missing_required_funnel: list[str] = []
    for fn_key in required_funnel:
        cnt = _lookup_metric(funnel_totals, fn_key)
        if not _is_strict_int(cnt) or cnt <= 0:
            missing_required_funnel.append(fn_key)

    missing_required_suites = [s for s in required_suites if s not in observed_suites]
    suite_count_violation = (
        f"observed suites={len(observed_suites)} < min required {min_suites}"
        if min_suites > 0 and len(observed_suites) < min_suites
        else None
    )

    co_occurrence_violations: list[str] = []
    if min_co_occurring > 0:
        if required_faults:
            for rf in required_faults:
                co_cnt = _lookup_metric(co_occurring_by_fault, rf) or 0
                if co_cnt < min_co_occurring:
                    co_occurrence_violations.append(
                        f"fault {rf!r} co-occurred with another fault in {co_cnt} seed(s) (min required: {min_co_occurring})"
                    )
        elif multi_fault_seeds < min_co_occurring:
            co_occurrence_violations.append(
                f"multi-fault seeds={multi_fault_seeds} < min required {min_co_occurring}"
            )

    ok = (
        not vacuous
        and not never_hits
        and not missing_required_faults
        and not missing_required_oracles
        and not missing_required_funnel
        and not missing_required_suites
        and suite_count_violation is None
        and not co_occurrence_violations
    )
    result = _envelope(
        "dst.gate.telemetry",
        ok=ok,
        verdict="PASS" if ok else "FAIL",
        mode=mode,
        seed_count=seed_count,
        vacuous_faults=vacuous,
        never_gate_violations=never_hits,
        fault_totals=fault_totals,
        oracle_totals=oracle_totals,
        funnel_totals=funnel_totals,
        observed_suites=sorted(observed_suites),
        multi_fault_seeds=multi_fault_seeds,
        co_occurring_seeds_by_fault=co_occurring_by_fault,
        missing_required_faults=missing_required_faults,
        missing_required_oracles=missing_required_oracles,
        missing_required_funnel=missing_required_funnel,
        missing_required_suites=missing_required_suites,
        suite_count_violation=suite_count_violation,
        co_occurrence_violations=co_occurrence_violations,
    )
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"# DST Honesty Telemetry Check ({mode}, seeds={seed_count})")
        print(f"- Vacuous faults (armed > 0 && fired == 0): `{len(vacuous)}`")
        for v in vacuous:
            print(f"  - `{v['name']}` (armed={v['armed']}, fired=0)")
        print(f"- Negative (`never!`) gate violations: `{len(never_hits)}`")
        for n in never_hits:
            print(f"  - `{n['name']}` (count={n['count']})")
        print(f"- Multi-fault co-occurring seeds: `{multi_fault_seeds}` / `{seed_count}`")
        if funnel_totals:
            print(f"- Lifecycle funnel totals: `{funnel_totals}`")
        if observed_suites:
            print(f"- Observed suites: `{len(observed_suites)}`")
        if missing_required_faults:
            print(f"- Missing required fired faults: `{', '.join(missing_required_faults)}`")
        if missing_required_oracles:
            print(f"- Missing required oracle checks: `{', '.join(missing_required_oracles)}`")
        if missing_required_funnel:
            print(f"- Missing required non-zero funnel stages: `{', '.join(missing_required_funnel)}`")
        if missing_required_suites:
            print(f"- Missing required suites: `{', '.join(missing_required_suites)}`")
        if suite_count_violation:
            print(f"- Suite count violation: {suite_count_violation}")
        for cv in co_occurrence_violations:
            print(f"- Co-occurrence violation: {cv}")
        print(f"- Verdict: **{result['verdict']}**")
    return 0 if ok else 1


def _run_sabotage_checks(
    work_dir: Path,
    run_cmd: str,
    build_cmd: str | None,
    expect_pattern: str | None,
    timeout: int,
) -> tuple[str, int, int | None, bool, str]:
    """Execute optional build check + DST run check under mutation."""
    build_exit: int | None = None
    if build_cmd:
        try:
            bproc = subprocess.run(
                build_cmd,
                shell=True,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return "ERROR_SABOTAGE_BUILD_TIMEOUT", -1, -1, False, "build timed out"
        build_exit = bproc.returncode
        if bproc.returncode != 0:
            excerpt = (bproc.stderr or bproc.stdout)[-1000:]
            return "ERROR_SABOTAGE_DID_NOT_COMPILE", -1, build_exit, False, excerpt

    try:
        proc = subprocess.run(
            run_cmd,
            shell=True,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "ERROR_SABOTAGE_RUN_TIMEOUT", -1, build_exit, False, "run timed out"

    combined = (proc.stderr + "\n" + proc.stdout).strip()
    if proc.returncode == 0:
        return "FAIL_THEATER_MUTATION_MISSED", proc.returncode, build_exit, False, combined[-1000:]

    if expect_pattern:
        matched = bool(re.search(expect_pattern, combined, re.I))
        if not matched:
            return "FAIL_UNEXPECTED_FAILURE_MODE", proc.returncode, build_exit, False, combined[-1000:]
        return "PASS_BUG_CAUGHT", proc.returncode, build_exit, True, combined[-1000:]

    return "PASS_BUG_CAUGHT", proc.returncode, build_exit, True, combined[-1000:]


def cmd_sabotage(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    sim_prefix = (args.sim_dir.strip("/") + "/") if args.sim_dir else None

    if args.worktree:
        if not args.patch_file:
            print("Error: --worktree requires --patch-file <diff_path>", file=sys.stderr)
            return 2
        patch_path = Path(args.patch_file).resolve()
        if not patch_path.is_file():
            print(f"Error: patch file not found: {patch_path}", file=sys.stderr)
            return 2

        wt_root = Path(tempfile.mkdtemp(prefix="dst-sabotage-wt-"))
        wt_dir = wt_root / "repo"
        wt_added = False
        try:
            _git(root, "worktree", "add", "--detach", str(wt_dir), "HEAD")
            wt_added = True
            apply_proc = _git(wt_dir, "apply", "--whitespace=nowarn", str(patch_path), check=False)
            if apply_proc.returncode != 0:
                print(f"Error: git apply failed in isolated worktree: {apply_proc.stderr.strip()}", file=sys.stderr)
                return 2
            modified = [f.strip() for f in _git(wt_dir, "diff", "--name-only").stdout.splitlines() if f.strip()]
            if not modified:
                print("Error: patch file produced no file modifications.", file=sys.stderr)
                return 2
            if sim_prefix and all(f.startswith(sim_prefix) for f in modified):
                print("Error: sabotage mutation only modified files inside sim_dir; mutate real production code instead.", file=sys.stderr)
                return 2

            verdict, run_exit, build_exit, pattern_ok, excerpt = _run_sabotage_checks(
                wt_dir, args.run_cmd, args.build_cmd, args.expect_pattern, args.timeout
            )
        finally:
            if wt_added:
                _git(root, "worktree", "remove", "--force", str(wt_dir), check=False)
            try:
                wt_root.rmdir()
            except OSError:
                pass

        result = _envelope(
            "dst.gate.sabotage",
            ok=verdict == "PASS_BUG_CAUGHT",
            verdict=verdict,
            mode="isolated-worktree",
            mutated_files=modified,
            reverted=True,
            main_worktree_untouched=True,
            build_exit_code=build_exit,
            sim_exit_code=run_exit,
            expect_pattern_matched=pattern_ok if args.expect_pattern else None,
        )
        if args.format == "json":
            print(json.dumps(result, indent=2))
        else:
            print("# Sabotage / Mutation Probe (Isolated Worktree)")
            print(f"- Mutated production files: {', '.join(f'`{f}`' for f in modified)}")
            print("- Main worktree untouched: `true`")
            if build_exit is not None:
                print(f"- Build exit code under mutation: `{build_exit}` (0 expected)")
            print(f"- DST exit code under mutation: `{run_exit}` (non-zero expected)")
            print(f"- Verdict: **{verdict}**")
            if verdict != "PASS_BUG_CAUGHT" and excerpt:
                print(f"- Output excerpt:\n```text\n{excerpt}\n```")
        if verdict == "PASS_BUG_CAUGHT":
            return 0
        if verdict.startswith("ERROR_"):
            return 2
        return 1

    # In-place mode (backward compatible, hardened with --target-file / --build-cmd / --expect-pattern)
    modified = [f.strip() for f in _git(root, "diff", "--name-only").stdout.splitlines() if f.strip()]
    if not modified:
        print("Error: no unstaged production mutation found in `git diff`. Apply a 1-line sabotage mutation first.", file=sys.stderr)
        return 2

    if args.target_file:
        allowed = {f.strip().lstrip("./") for f in args.target_file}
        unexpected = [f for f in modified if f not in allowed]
        if unexpected:
            print(
                f"Error: unrelated dirty files present ({', '.join(unexpected)}); clean worktree or use --worktree --patch-file.",
                file=sys.stderr,
            )
            return 2

    if sim_prefix and all(f.startswith(sim_prefix) for f in modified):
        print("Error: sabotage mutation only modified files inside sim_dir; mutate real production code instead.", file=sys.stderr)
        return 2

    try:
        verdict, run_exit, build_exit, pattern_ok, excerpt = _run_sabotage_checks(
            root, args.run_cmd, args.build_cmd, args.expect_pattern, args.timeout
        )
    finally:
        _git(root, "checkout", "--", *modified)

    result = _envelope(
        "dst.gate.sabotage",
        ok=verdict == "PASS_BUG_CAUGHT",
        verdict=verdict,
        mode="in-place",
        mutated_files=modified,
        reverted=True,
        build_exit_code=build_exit,
        sim_exit_code=run_exit,
        expect_pattern_matched=pattern_ok if args.expect_pattern else None,
    )
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print("# Sabotage / Mutation Probe")
        print(f"- Mutated production files: {', '.join(f'`{f}`' for f in modified)}")
        print("- Reverted cleanly: `true`")
        if build_exit is not None:
            print(f"- Build exit code under mutation: `{build_exit}` (0 expected)")
        print(f"- DST exit code under mutation: `{run_exit}` (non-zero expected)")
        print(f"- Verdict: **{verdict}**")
        if verdict != "PASS_BUG_CAUGHT" and excerpt:
            print(f"- Output excerpt:\n```text\n{excerpt}\n```")

    if verdict == "PASS_BUG_CAUGHT":
        return 0
    if verdict.startswith("ERROR_"):
        return 2
    return 1


def _check_staleness(root: Path, persistent_dir: Path, head_rev: str | None) -> dict[str, Any]:
    """Check version drift on persistent blueprint.md, exclusions.json, and coverage_ledger.jsonl."""
    blueprint_path = persistent_dir / "blueprint.md"
    exclusions_path = persistent_dir / "exclusions.json"
    ledger_path = persistent_dir / "coverage_ledger.jsonl"

    # 1. Blueprint staleness
    bp_status: dict[str, Any] = {"status": "missing"}
    if blueprint_path.is_file():
        text = blueprint_path.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"^\s*(?:-\s*)?Revision:\s*([0-9a-fA-F]{7,40})\b", text, re.M)
        if not m:
            bp_status = {"status": "unversioned", "recorded_rev": None, "head_rev": head_rev}
        else:
            rec = m.group(1)
            fresh = bool(head_rev and (head_rev.startswith(rec) or rec.startswith(head_rev)))
            bp_status = {
                "status": "fresh" if fresh else "stale",
                "recorded_rev": rec,
                "head_rev": head_rev,
            }

    # 2. Exclusions staleness (canonical v2 dst.exclusions schema)
    exc_status: dict[str, Any] = {"status": "missing", "total": 0, "stale_entries": []}
    if exclusions_path.is_file():
        try:
            raw = json.loads(exclusions_path.read_text(encoding="utf-8"))
            if (
                not isinstance(raw, dict)
                or raw.get("schema_version") != SCHEMA_VERSION
                or raw.get("kind") != "dst.exclusions"
                or not isinstance(raw.get("entries"), list)
            ):
                raise ValueError("invalid dst.exclusions envelope")
            entries = raw["entries"]
        except (ValueError, AttributeError):
            exc_status = {"status": "malformed", "total": 0, "stale_entries": []}
        else:
            stale: list[dict[str, Any]] = []
            for idx, item in enumerate(entries):
                if not isinstance(item, dict):
                    continue
                reasons: list[str] = []
                anchored_rev = item.get("anchored_rev")
                if anchored_rev and head_rev and not (head_rev.startswith(anchored_rev) or anchored_rev.startswith(head_rev)):
                    reasons.append(f"revision drifted ({anchored_rev[:8]} -> {head_rev[:8]})")
                rel_file = item.get("file")
                expected_hash = item.get("file_sha256")
                if rel_file and expected_hash:
                    fp = (root / rel_file).resolve()
                    if not fp.is_file():
                        reasons.append(f"anchored file missing ({rel_file})")
                    elif _file_sha256(fp) != expected_hash:
                        reasons.append(f"file content changed ({rel_file})")
                if not anchored_rev and not expected_hash:
                    reasons.append("unversioned exclusion (no anchored_rev or file_sha256)")
                if reasons:
                    stale.append({"index": idx, "id": item.get("id") or rel_file or f"entry-{idx}", "reasons": reasons})
            exc_status = {
                "status": "stale" if stale else "fresh",
                "total": len(entries),
                "stale_entries": stale,
            }

    # 3. Coverage ledger summary
    ledger_summary: dict[str, Any] = {"status": "missing", "counts": {}}
    if ledger_path.is_file():
        counts = {s: 0 for s in VALID_LEDGER_STATUSES}
        total = 0
        for line in ledger_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            st = row.get("status", "open")
            counts[st] = counts.get(st, 0) + 1
            total += 1
        ledger_summary = {
            "status": "complete" if total > 0 and counts.get("open", 0) == 0 else "open_rows",
            "total": total,
            "counts": counts,
        }

    return {
        "blueprint": bp_status,
        "exclusions": exc_status,
        "coverage_ledger": ledger_summary,
    }


def resolve_external_paths(root: Path) -> dict[str, Any]:
    """Return zero-intrusion reusable-state and temporary directories strictly outside target repo.

    Defaults to the platform temporary directory (sandbox-safe, never writes under ~/.local).
    Set DST_STATE_DIR to opt into a custom durable state root.
    """
    repo_hash = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", root.name).strip("-") or "repo"
    temp_root = Path(tempfile.gettempdir())
    state_base = os.environ.get("DST_STATE_DIR")
    persistent_root = Path(state_base) / "dst" if state_base else temp_root / "dst-state"
    persistent_dir = persistent_root / f"{slug}-{repo_hash}"
    temp_dir = temp_root / f"dst-tmp-{slug}-{repo_hash}"
    head_rev = _git_head_rev(root)
    return {
        "repo": str(root.resolve()),
        "head_rev": head_rev,
        "persistent_dir": str(persistent_dir),
        "blueprint_path": str(persistent_dir / "blueprint.md"),
        "exclusions_path": str(persistent_dir / "exclusions.json"),
        "coverage_ledger_path": str(persistent_dir / "coverage_ledger.jsonl"),
        "temporary_dir": str(temp_dir),
        "staleness": _check_staleness(root, persistent_dir, head_rev),
    }


def cmd_state_paths(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    paths = resolve_external_paths(root)
    if args.mkdir:
        Path(paths["persistent_dir"]).mkdir(parents=True, exist_ok=True)
        Path(paths["temporary_dir"]).mkdir(parents=True, exist_ok=True)
    if args.format == "json":
        print(json.dumps(_envelope("dst.state_paths", ok=True, verdict="PASS", **paths), indent=2))
    else:
        print(f"# External DST Storage (`{root.name}`)")
        if paths["head_rev"]:
            print(f"- Current HEAD revision: `{paths['head_rev'][:12]}`")
        print(f"- Persistent dir (reusable blueprint/exclusions/ledger): `{paths['persistent_dir']}`")
        print(f"- Blueprint path: `{paths['blueprint_path']}` (status: `{paths['staleness']['blueprint']['status']}`)")
        print(f"- Exclusions path: `{paths['exclusions_path']}` (status: `{paths['staleness']['exclusions']['status']}`)")
        print(f"- Coverage ledger path: `{paths['coverage_ledger_path']}` (status: `{paths['staleness']['coverage_ledger']['status']}`)")
        print(f"- Temporary dir (disposable reports/probes): `{paths['temporary_dir']}`")
    return 0


def _build_dynamic_review_plan(
    inventory: dict[str, Any],
    usable_slots: int,
    scope_mode: str,
    open_ledger_rows: int,
) -> dict[str, Any]:
    """Deterministically size reviewer count & sharding while keeping all 3 dimensions mandatory."""
    sim_files = inventory["sim_source_files"]
    sim_lines = inventory["sim_source_lines"]
    prod_pkgs = list(inventory["prod_packages_referenced"].keys())
    has_fault_seams = inventory["fault_seam_hits"] > 0

    if scope_mode == "incremental" or (
        sim_files <= 6 and sim_lines <= 1200 and len(prod_pkgs) <= 2 and open_ledger_rows <= 15
    ):
        workers = [
            {
                "id": "reviewer-all",
                "role": "Combined Zero-Bias Auditor (Wiring + Faults + Oracle)",
                "dimensions": ["wiring", "faults", "oracle"],
                "scope": inventory["sim_dir"],
                "read_only": True,
            }
        ]
        return {
            "tier": "S",
            "rationale": f"Small/focused harness ({sim_files} files, {sim_lines} lines, {len(prod_pkgs)} prod pkgs); 1 fresh zero-bias reviewer avoids 3x redundant reads.",
            "max_concurrent_workers": 1,
            "workers": workers,
            "centralized_tail": ["imports", "determinism", "telemetry", "sabotage", "reconcile"],
        }

    if sim_files <= 20 and sim_lines <= 4000 and len(prod_pkgs) <= 3:
        if has_fault_seams:
            workers = [
                {
                    "id": "reviewer-wiring",
                    "role": "Real-Logic Wiring Auditor",
                    "dimensions": ["wiring"],
                    "scope": inventory["sim_dir"],
                    "read_only": True,
                },
                {
                    "id": "reviewer-faults",
                    "role": "Fault Injection Depth Auditor",
                    "dimensions": ["faults"],
                    "scope": inventory["sim_dir"],
                    "read_only": True,
                },
                {
                    "id": "reviewer-oracle",
                    "role": "State & Oracle Depth Auditor",
                    "dimensions": ["oracle"],
                    "scope": inventory["sim_dir"],
                    "read_only": True,
                },
            ]
        else:
            workers = [
                {
                    "id": "reviewer-wiring",
                    "role": "Real-Logic Wiring Auditor",
                    "dimensions": ["wiring"],
                    "scope": inventory["sim_dir"],
                    "read_only": True,
                },
                {
                    "id": "reviewer-faults-oracle",
                    "role": "Faults & State/Oracle Auditor",
                    "dimensions": ["faults", "oracle"],
                    "scope": inventory["sim_dir"],
                    "read_only": True,
                },
            ]
        return {
            "tier": "M",
            "rationale": (
                f"Medium harness ({sim_files} files, {sim_lines} lines, {len(prod_pkgs)} prod pkgs); "
                f"split into {len(workers)} orthogonal read-only dimension reviewers."
            ),
            "max_concurrent_workers": min(len(workers), max(1, usable_slots)),
            "workers": workers,
            "centralized_tail": ["imports", "determinism", "telemetry", "sabotage", "reconcile"],
        }

    # Tier L: shard by production package or sim subdir + 1 dedicated cross-cutting Oracle/Determinism worker
    shard_targets = prod_pkgs if len(prod_pkgs) >= 2 else (inventory["sim_subdirs"] or [inventory["sim_dir"]])
    workers = []
    for idx, target in enumerate(shard_targets, start=1):
        slug = re.sub(r"[^a-z0-9_-]+", "-", target.lower()).strip("-") or f"slice-{idx}"
        workers.append(
            {
                "id": f"shard-{slug}",
                "role": f"Subsystem Auditor ({target}): Wiring + Faults",
                "dimensions": ["wiring", "faults"],
                "scope": target,
                "read_only": True,
            }
        )
    workers.append(
        {
            "id": "reviewer-global-oracle",
            "role": "Global State, Oracle & Determinism Auditor",
            "dimensions": ["oracle"],
            "scope": inventory["sim_dir"],
            "read_only": True,
        }
    )
    return {
        "tier": "L",
        "rationale": (
            f"Large harness ({sim_files} files, {sim_lines} lines, {len(prod_pkgs)} prod pkgs); "
            f"sharded into {len(shard_targets)} subsystem workers + 1 global oracle worker (bounded by usable_slots={usable_slots})."
        ),
        "max_concurrent_workers": min(len(workers), max(1, usable_slots)),
        "workers": workers,
        "centralized_tail": ["imports", "determinism", "telemetry", "sabotage", "reconcile"],
    }


def cmd_preflight(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    sim_dir = (root / args.sim_dir).resolve()
    if not sim_dir.is_dir():
        print(f"Error: sim directory not found: {sim_dir}", file=sys.stderr)
        return 2

    checks: list[dict[str, Any]] = []
    paths = resolve_external_paths(root)
    inventory = _scan_sim_imports(root, sim_dir, args.prod_dir, min_prod_packages=1)

    # 1. Subagent availability (fail closed for independent APPROVED certification)
    subagents_ok = args.subagents_available.lower() == "true"
    checks.append(
        {
            "capability": "independent_reviewer_subagent",
            "severity": "block",
            "status": "pass" if subagents_ok else "fail",
            "reason": (
                "Fresh independent reviewer subagents available."
                if subagents_ok
                else "Subagent delegation unavailable; cannot grant independent APPROVED certification (explicit SELF_AUDIT_ONLY downgrade required)."
            ),
        }
    )

    # 2. Real production package wiring sanity check
    checks.append(
        {
            "capability": "prod_package_imports",
            "severity": "warn",
            "status": "pass" if inventory["verdict"] == "PASS" else "fail",
            "reason": (
                f"Detected {len(inventory['prod_packages_referenced'])} referenced production package(s)."
                if inventory["verdict"] == "PASS"
                else "Zero production package imports detected in sim_dir (likely simulated theater or pass --prod-dir)."
            ),
        }
    )

    # 3. Git working tree cleanliness (protects against sabotage clobbering uncommitted edits)
    dirty = _git_dirty_files(root)
    if dirty is None:
        checks.append(
            {
                "capability": "git_worktree_clean",
                "severity": "warn",
                "status": "fail",
                "reason": "Target is not a Git repository; isolated worktree sabotage is unavailable.",
            }
        )
    elif dirty:
        checks.append(
            {
                "capability": "git_worktree_clean",
                "severity": "warn" if args.use_worktree else "block",
                "status": "fail",
                "reason": (
                    f"Working tree has {len(dirty)} uncommitted file(s): {', '.join(dirty[:5])}. "
                    + (
                        "Isolated --worktree sabotage will test committed HEAD without touching local edits."
                        if args.use_worktree
                        else "Clean working tree before in-place sabotage, or pass --use-worktree."
                    )
                ),
            }
        )
    else:
        checks.append(
            {
                "capability": "git_worktree_clean",
                "severity": "block",
                "status": "pass",
                "reason": "Git working tree is clean.",
            }
        )

    # 4. Optional baseline run check
    if args.run_cmd:
        try:
            proc = subprocess.run(
                args.run_cmd,
                shell=True,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=args.timeout,
            )
            base_ok = proc.returncode == 0
            reason = (
                "Baseline --run-cmd passed (exit 0)."
                if base_ok
                else f"Baseline --run-cmd failed (exit {proc.returncode}); fix failing baseline before running dst-verify."
            )
        except subprocess.TimeoutExpired:
            base_ok = False
            reason = f"Baseline --run-cmd timed out after {args.timeout}s."
        checks.append(
            {
                "capability": "baseline_run_passes",
                "severity": "block",
                "status": "pass" if base_ok else "fail",
                "reason": reason,
            }
        )

    # 5. Staleness advisory
    stale_bp = paths["staleness"]["blueprint"]["status"] == "stale"
    stale_exc = paths["staleness"]["exclusions"]["status"] == "stale"
    if stale_bp or stale_exc:
        checks.append(
            {
                "capability": "persistent_state_freshness",
                "severity": "suggest",
                "status": "fail",
                "reason": "Persistent blueprint.md or exclusions.json is stale relative to HEAD; re-verify before trusting prior entries.",
            }
        )

    open_rows = paths["staleness"]["coverage_ledger"].get("counts", {}).get("open", 0)
    plan = _build_dynamic_review_plan(inventory, args.usable_slots, args.scope_mode, open_rows)
    blocked = any(c["severity"] == "block" and c["status"] == "fail" for c in checks)
    ok = not blocked
    verdict = "READY" if ok else "BLOCKED"

    result = _envelope(
        "dst.gate.preflight",
        ok=ok,
        verdict=verdict,
        repo=str(root),
        head_rev=paths["head_rev"],
        sim_inventory=inventory,
        staleness=paths["staleness"],
        checks=checks,
        recommended_plan=plan,
    )
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"# DST Verify Preflight (`{root.name}`)")
        print(f"- Verdict: **{verdict}**")
        print(f"- Recommended Tier: **`Tier {plan['tier']}`** ({len(plan['workers'])} worker(s), max concurrent `{plan['max_concurrent_workers']}`)")
        print(f"- Rationale: {plan['rationale']}")
        print("## Checks")
        for c in checks:
            print(f"- [{c['status'].upper()} / {c['severity']}] `{c['capability']}`: {c['reason']}")
        print("## Worker Assignments (All Read-Only; Sabotage Runs Centrally)")
        for w in plan["workers"]:
            print(f"- `{w['id']}` ({', '.join(w['dimensions'])}): {w['role']} [scope: `{w['scope']}`]")
    return 0 if ok else 1


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{path}:{lineno}: expected JSON object")
        rows.append(obj)
    return rows


@contextmanager
def _ledger_writer(path: Path):
    """Serialize read-modify-write operations on coverage_ledger.jsonl."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _write_jsonl_atomic(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False,
    ) as temp:
        tmp_path = Path(temp.name)
        try:
            for row in rows:
                temp.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            temp.close()
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)


def _req_nonempty_str(obj: dict[str, Any], field: str) -> str:
    val = obj.get(field)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return val.strip()


def _opt_nonempty_str(obj: dict[str, Any], field: str) -> str | None:
    val = obj.get(field)
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{field} must be a non-empty string when provided")
    return val.strip()


def _parse_feedback_findings(path: str, default_rev: str | None) -> list[dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("findings"), list) or not raw["findings"]:
        raise ValueError("feedback JSON must be an object with a non-empty 'findings' array")
    rows: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for idx, item in enumerate(raw["findings"]):
        if not isinstance(item, dict):
            raise ValueError(f"findings[{idx}] must be an object")
        source_kind = _req_nonempty_str(item, "source_kind")
        if source_kind not in FEEDBACK_SOURCES:
            raise ValueError(
                f"findings[{idx}]: invalid source_kind {source_kind!r} (expected one of {sorted(FEEDBACK_SOURCES)})"
            )
        source_ref = _req_nonempty_str(item, "source_ref")
        dedup_key = (source_kind, source_ref)
        if dedup_key in seen_keys:
            raise ValueError(f"duplicate feedback finding in input: ({source_kind!r}, {source_ref!r})")
        seen_keys.add(dedup_key)

        gap_types_raw = item.get("gap_types")
        gap_types: list[str] = []
        if gap_types_raw is not None:
            if not isinstance(gap_types_raw, list):
                raise ValueError(f"findings[{idx}]: gap_types must be a list")
            for g in gap_types_raw:
                if not isinstance(g, str) or g not in VALID_GAP_TYPES:
                    raise ValueError(
                        f"findings[{idx}]: invalid gap_type {g!r} (expected one of {sorted(VALID_GAP_TYPES)})"
                    )
                if g not in gap_types:
                    gap_types.append(g)

        primitives_raw = item.get("primitives")
        primitives: list[str] = []
        if primitives_raw is not None:
            if not isinstance(primitives_raw, list) or any(
                not isinstance(p, str) or not p.strip() for p in primitives_raw
            ):
                raise ValueError(f"findings[{idx}]: primitives must be a list of non-empty strings")
            primitives = list(dict.fromkeys(p.strip() for p in primitives_raw))

        key_bytes = json.dumps([source_kind, source_ref], ensure_ascii=False).encode("utf-8")
        row_id = "fb-" + hashlib.sha256(key_bytes).hexdigest()[:10]
        rows.append({
            "row_id": row_id,
            "kind": "feedback",
            "source_kind": source_kind,
            "source_ref": source_ref,
            "summary": _req_nonempty_str(item, "summary"),
            "boundary": _opt_nonempty_str(item, "boundary"),
            "invariant": _opt_nonempty_str(item, "invariant"),
            "gap_types": gap_types,
            "primitives": primitives,
            "anchored_rev": _opt_nonempty_str(item, "anchored_rev") or default_rev,
            "status": "open",
            "coverage_ref": None,
            "reason": None,
        })
    return rows


def cmd_ledger(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    paths = resolve_external_paths(root)
    ledger_path = Path(args.ledger).resolve() if args.ledger else Path(paths["coverage_ledger_path"])
    head_rev = paths["head_rev"]

    try:
        if args.action == "init":
            with _ledger_writer(ledger_path):
                existing_rows = _read_jsonl(ledger_path)
                by_id: dict[str, dict[str, Any]] = {r["row_id"]: r for r in existing_rows if "row_id" in r}
                added = 0
                feedback_ids: list[str] = []

                if args.audit_json:
                    audit = json.loads(Path(args.audit_json).read_text(encoding="utf-8"))
                    for dw in audit.get("dual_write_candidates", []):
                        key = f"dw:{dw['file']}:{dw['external_line']}:{dw['commit_line']}"
                        rid = "dw-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
                        if rid not in by_id:
                            by_id[rid] = {
                                "row_id": rid,
                                "kind": "dual_write",
                                "source_ref": f"{dw['file']}:{dw['external_line']}-{dw['commit_line']}",
                                "summary": f"Dual-write window: {dw['external_snippet']} -> {dw['commit_snippet']}",
                                "gap_types": [],
                                "primitives": [],
                                "anchored_rev": head_rev,
                                "status": "open",
                                "coverage_ref": None,
                                "reason": None,
                            }
                            added += 1
                    for cat, items in audit.get("findings_by_category", {}).items():
                        for item in items:
                            key = f"seam:{item['rule_id']}:{item['file']}:{item['line']}"
                            rid = "seam-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
                            if rid not in by_id:
                                by_id[rid] = {
                                    "row_id": rid,
                                    "kind": "seam",
                                    "category": cat,
                                    "source_ref": f"{item['file']}:{item['line']}",
                                    "summary": f"{item['rule_id']}: {item['snippet']}",
                                    "gap_types": [],
                                    "primitives": [],
                                    "anchored_rev": head_rev,
                                    "status": "open",
                                    "coverage_ref": None,
                                    "reason": None,
                                }
                                added += 1

                if args.bugfixes_json:
                    bugfixes = json.loads(Path(args.bugfixes_json).read_text(encoding="utf-8"))
                    for c in bugfixes.get("commits", []):
                        if c.get("score", 0) < args.min_bugfix_score:
                            continue
                        sha10 = str(c["sha"])[:10]
                        rid = f"bug-{sha10}"
                        if rid not in by_id:
                            by_id[rid] = {
                                "row_id": rid,
                                "kind": "bugfix",
                                "source_ref": sha10,
                                "prod_files": c.get("prod_files", []),
                                "signals": c.get("signals", []),
                                "summary": c.get("subject", ""),
                                "gap_types": [],
                                "primitives": [],
                                "anchored_rev": head_rev,
                                "status": "open",
                                "coverage_ref": None,
                                "reason": None,
                            }
                            added += 1

                if getattr(args, "feedback_json", None):
                    for fb_row in _parse_feedback_findings(args.feedback_json, head_rev):
                        rid = fb_row["row_id"]
                        feedback_ids.append(rid)
                        if rid not in by_id:
                            by_id[rid] = fb_row
                            added += 1

                ordered = [by_id[k] for k in sorted(by_id)]
                _write_jsonl_atomic(ledger_path, ordered)
                out = _envelope(
                    "dst.ledger.init",
                    ok=True,
                    verdict="PASS",
                    action="init",
                    ledger_path=str(ledger_path),
                    total_rows=len(ordered),
                    added_rows=added,
                    preserved_rows=len(ordered) - added,
                )
                if feedback_ids:
                    out["feedback_row_ids"] = sorted(feedback_ids)
                if args.format == "json":
                    print(json.dumps(out, indent=2))
                else:
                    print(f"# Coverage Ledger Initialized (`{ledger_path}`)")
                    print(f"- Total seed rows: `{out['total_rows']}` (added `{added}`, preserved `{out['preserved_rows']}`)")
                    for rid in sorted(feedback_ids):
                        print(f"- Feedback row: `{rid}`")
                return 0

        if args.action == "close":
            if not args.row_id or not args.status:
                raise ValueError("--action close requires --row-id and --status")
            with _ledger_writer(ledger_path):
                if not ledger_path.is_file():
                    raise ValueError(f"coverage ledger not found: {ledger_path}")
                rows = _read_jsonl(ledger_path)
                row = next((r for r in rows if r.get("row_id") == args.row_id), None)
                if row is None:
                    raise ValueError(f"unknown ledger row_id: {args.row_id!r}")
                if args.status == "covered":
                    if not args.coverage_ref or not args.coverage_ref.strip():
                        raise ValueError("--status covered requires non-empty --coverage-ref")
                    if args.reason is not None:
                        raise ValueError("--status covered cannot be combined with --reason")
                    row["coverage_ref"] = args.coverage_ref.strip()
                    row["reason"] = None
                else:
                    if not args.reason or not args.reason.strip():
                        raise ValueError(f"--status {args.status} requires non-empty --reason")
                    if args.coverage_ref is not None:
                        raise ValueError(f"--status {args.status} cannot be combined with --coverage-ref")
                    row["coverage_ref"] = None
                    row["reason"] = args.reason.strip()

                if getattr(args, "gap_type", None):
                    existing_gaps = list(row.get("gap_types") or [])
                    for g in args.gap_type:
                        if g not in existing_gaps:
                            existing_gaps.append(g)
                    row["gap_types"] = existing_gaps
                if getattr(args, "primitive", None):
                    existing_prims = list(row.get("primitives") or [])
                    for p in args.primitive:
                        ps = p.strip()
                        if ps and ps not in existing_prims:
                            existing_prims.append(ps)
                    row["primitives"] = existing_prims

                row["status"] = args.status
                _write_jsonl_atomic(ledger_path, rows)
                if args.format == "json":
                    print(
                        json.dumps(
                            _envelope("dst.ledger.close", ok=True, verdict="PASS", action="close", row=row),
                            indent=2,
                        )
                    )
                else:
                    print(f"- Closed `{row['row_id']}` -> `{row['status']}`")
                return 0
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    # action == "check"
    if not ledger_path.is_file():
        print(f"Error: coverage ledger not found: {ledger_path}", file=sys.stderr)
        return 2
    rows = _read_jsonl(ledger_path)
    counts = {s: 0 for s in VALID_LEDGER_STATUSES}
    errors: list[str] = []
    open_ids: list[str] = []

    for idx, row in enumerate(rows, start=1):
        rid = row.get("row_id") or f"row-{idx}"
        st = row.get("status")
        if st not in VALID_LEDGER_STATUSES:
            errors.append(f"{rid}: invalid status {st!r}")
            continue
        counts[st] += 1
        if st == "open":
            open_ids.append(rid)
        elif st == "covered" and not str(row.get("coverage_ref") or "").strip():
            errors.append(f"{rid}: status='covered' requires non-empty coverage_ref")
        elif st in ("not_applicable", "deferred") and not str(row.get("reason") or "").strip():
            errors.append(f"{rid}: status={st!r} requires non-empty reason")

    ok = len(open_ids) == 0 and len(errors) == 0
    result = _envelope(
        "dst.ledger.check",
        ok=ok,
        verdict="PASS" if ok else "FAIL_UNCLOSED_ROWS",
        action="check",
        ledger_path=str(ledger_path),
        total_rows=len(rows),
        counts=counts,
        open_row_ids=open_ids,
        errors=errors,
    )
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        print(f"# Coverage Ledger Closure Check (`{ledger_path}`)")
        print(f"- Total rows: `{len(rows)}` | counts: `{counts}`")
        if open_ids:
            print(f"- Open rows ({len(open_ids)}): {', '.join(f'`{i}`' for i in open_ids[:20])}")
        for err in errors:
            print(f"- Error: {err}")
        print(f"- Verdict: **{result['verdict']}**")
    return 0 if ok else 1


def _validate_repo_file(root: Path, raw_path: str, line_cache: dict[Path, int]) -> tuple[str | None, int | None, str | None]:
    if not isinstance(raw_path, str) or not raw_path.strip() or "\0" in raw_path:
        return None, None, f"invalid path {raw_path!r}"
    norm = raw_path.strip().replace("\\", "/")
    pp = PurePosixPath(norm)
    if pp.is_absolute() or ".." in pp.parts:
        return None, None, f"path must be repo-relative without traversal: {raw_path!r}"
    resolved = (root / norm).resolve()
    try:
        rel = resolved.relative_to(root).as_posix()
    except ValueError:
        return None, None, f"path escapes repository root: {raw_path!r}"
    if not resolved.is_file():
        return None, None, f"file does not exist in repository: {raw_path!r}"
    if resolved not in line_cache:
        line_cache[resolved] = len(resolved.read_bytes().splitlines())
    return rel, line_cache[resolved], None


def _validate_location(root: Path, loc: str, line_cache: dict[Path, int]) -> tuple[str | None, str | None]:
    if not isinstance(loc, str) or not loc.strip():
        return None, "location must be a non-empty 'path:line' string"
    m = LOCATION_RE.match(loc.strip())
    if not m:
        return None, f"location must match 'path:line' or 'path:start-end', got {loc!r}"
    rel, max_lines, err = _validate_repo_file(root, m.group("path"), line_cache)
    if err or rel is None or max_lines is None:
        return None, err
    start = int(m.group("start"))
    end = int(m.group("end")) if m.group("end") else start
    if start < 1 or end < start or end > max_lines:
        return None, f"line range {start}-{end} out of bounds for {rel} (max {max_lines})"
    canonical = f"{rel}:{start}" if start == end else f"{rel}:{start}-{end}"
    return canonical, None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False,
    ) as temp:
        tmp_path = Path(temp.name)
        try:
            temp.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            temp.close()
            tmp_path.replace(path)
        finally:
            tmp_path.unlink(missing_ok=True)


def cmd_exclusions(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    paths = resolve_external_paths(root)
    exc_path = Path(args.exclusions).resolve() if args.exclusions else Path(paths["exclusions_path"])
    head_rev = paths["head_rev"]

    if args.action == "add":
        if not args.id or not args.file or not args.reason:
            print("Error: --action add requires --id, --file, and --reason", file=sys.stderr)
            return 2
        rel, _, err = _validate_repo_file(root, args.file, {})
        if err or rel is None:
            print(f"Error: invalid --file: {err}", file=sys.stderr)
            return 2
        file_sha = _file_sha256((root / rel).resolve())
        entries: list[dict[str, Any]] = []
        if exc_path.is_file():
            try:
                raw = json.loads(exc_path.read_text(encoding="utf-8"))
                if (
                    not isinstance(raw, dict)
                    or raw.get("schema_version") != SCHEMA_VERSION
                    or raw.get("kind") != "dst.exclusions"
                    or not isinstance(raw.get("entries"), list)
                ):
                    raise ValueError("existing exclusions.json is not valid v2 dst.exclusions")
                entries = list(raw["entries"])
            except (OSError, ValueError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
        new_entry = {
            "id": args.id.strip(),
            "file": rel,
            "file_sha256": file_sha,
            "anchored_rev": head_rev,
            "reason": args.reason.strip(),
        }
        replaced = False
        for idx, e in enumerate(entries):
            if isinstance(e, dict) and e.get("id") == new_entry["id"]:
                entries[idx] = new_entry
                replaced = True
                break
        if not replaced:
            entries.append(new_entry)
        doc = {
            "schema_version": SCHEMA_VERSION,
            "kind": "dst.exclusions",
            "entries": entries,
        }
        _write_json_atomic(exc_path, doc)
        out = _envelope(
            "dst.exclusions.add",
            ok=True,
            verdict="PASS",
            exclusions_path=str(exc_path),
            entry=new_entry,
            total_entries=len(entries),
        )
        if args.format == "json":
            print(json.dumps(out, indent=2))
        else:
            print(f"- Recorded exclusion `{new_entry['id']}` for `{rel}` in `{exc_path}`")
        return 0

    # action == "check"
    if not exc_path.is_file():
        print(f"Error: exclusions file not found: {exc_path}", file=sys.stderr)
        return 2
    staleness = _check_staleness(root, exc_path.parent, head_rev)["exclusions"]
    # If custom filename was passed, validate directly
    if exc_path.name != "exclusions.json":
        try:
            raw = json.loads(exc_path.read_text(encoding="utf-8"))
            if (
                not isinstance(raw, dict)
                or raw.get("schema_version") != SCHEMA_VERSION
                or raw.get("kind") != "dst.exclusions"
                or not isinstance(raw.get("entries"), list)
            ):
                staleness = {"status": "malformed", "total": 0, "stale_entries": []}
        except ValueError:
            staleness = {"status": "malformed", "total": 0, "stale_entries": []}
    ok = staleness["status"] == "fresh"
    out = _envelope(
        "dst.exclusions.check",
        ok=ok,
        verdict="PASS" if ok else "FAIL_STALE_OR_MALFORMED",
        exclusions_path=str(exc_path),
        **staleness,
    )
    if args.format == "json":
        print(json.dumps(out, indent=2))
    else:
        print(f"# Exclusions Check (`{exc_path}`)")
        print(f"- Status: `{staleness['status']}` | total: `{staleness['total']}` | stale: `{len(staleness['stale_entries'])}`")
        print(f"- Verdict: **{out['verdict']}**")
    return 0 if ok else 1


def _classify_gate_payload(payload: dict[str, Any]) -> tuple[str, bool, str]:
    if not isinstance(payload, dict):
        return "unknown", False, "gate payload is not a JSON object"
    if payload.get("schema_version") != SCHEMA_VERSION:
        return "unknown", False, f"expected schema_version={SCHEMA_VERSION}"
    kind = payload.get("kind")
    gtype = GATE_KINDS.get(kind) if isinstance(kind, str) else None
    if not gtype:
        return "unknown", False, f"unrecognized gate kind {kind!r}"
    ok = payload.get("ok")
    verdict = payload.get("verdict")
    if not isinstance(ok, bool) or not isinstance(verdict, str) or not verdict.strip():
        return "unknown", False, f"gate {kind!r} missing boolean 'ok' or string 'verdict'"
    return gtype, ok, verdict


def _render_reconcile_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# DST Verify Reconciled Audit (`{Path(summary['repo']).name}`)",
        "",
        f"- Final Verdict: **`{summary['verdict']}`**",
        f"- Passes evaluated: `{summary['passes_evaluated']}` (saturation: `{summary['saturation_status']}`)",
        f"- Dimensions covered: `{', '.join(summary['dimensions_covered'])}` (missing: `{', '.join(summary['missing_dimensions']) or 'none'}`)",
        f"- Mechanical gates executed: `{', '.join(sorted(summary['gates'].keys())) or 'none'}` (missing required: `{', '.join(summary['missing_gates']) or 'none'}`)",
        f"- Blocking findings (deduped): `{len(summary['blocking_findings'])}` | Advisory findings: `{len(summary['advisory_findings'])}`",
        f"- Contract/validation errors: `{len(summary['contract_errors'])}`",
        "",
        "## Reviewer Summary",
        "| Reviewer | Pass | Dimensions | Proof Type | Files Read | Verdict | Blocking |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in summary["reviewers"]:
        lines.append(
            f"| `{r['reviewer']}` | {r['pass']} | {', '.join(r['dimensions'])} | `{r['proof_type']}` | "
            f"{r['reviewed_files_count']} | `{r['verdict']}` | {r['blocking_count']} |"
        )
    lines.append("")

    lines.append("## Mechanical Gates")
    lines.append("| Gate | Status | Raw Verdict |")
    lines.append("| --- | --- | --- |")
    for gname in ("imports", "determinism", "telemetry", "sabotage", "preflight"):
        if gname in summary["gates"]:
            g = summary["gates"][gname]
            lines.append(f"| `{gname}` | `{'PASS' if g['passed'] else 'FAIL'}` | `{g['raw_verdict']}` |")
    lines.append("")

    if summary["contract_errors"]:
        lines.append("## Contract & Evidence Errors (Blocking)")
        for err in summary["contract_errors"]:
            lines.append(f"- {err}")
        lines.append("")

    if summary["blocking_findings"]:
        lines.append("## Blocking Findings (Deduplicated)")
        for idx, f in enumerate(summary["blocking_findings"], start=1):
            lines.append(f"{idx}. **{f['title']}** (`{f['location']}`) — reported by {', '.join(f['reviewers'])}")
            lines.append(f"   - Evidence: {f['evidence']}")
            if f.get("remediation"):
                lines.append(f"   - Remediation: {f['remediation']}")
        lines.append("")

    if summary["advisory_findings"]:
        lines.append("## Advisory Findings")
        for idx, f in enumerate(summary["advisory_findings"], start=1):
            lines.append(f"{idx}. **{f['title']}** (`{f['location']}`) — {f['evidence']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def cmd_reconcile(args: argparse.Namespace) -> int:
    root = args.repo.resolve()
    line_cache: dict[Path, int] = {}
    contract_errors: list[str] = []
    required_dims = [d.strip() for d in args.required_dimensions.split(",") if d.strip()]
    required_gates = [g.strip() for g in args.required_gates.split(",") if g.strip()]

    # 1. Load mechanical gates
    gates: dict[str, dict[str, Any]] = {}
    for gpath in args.gate_json or []:
        p = Path(gpath)
        if not p.is_file():
            contract_errors.append(f"gate file not found: {gpath}")
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as exc:
            contract_errors.append(f"invalid gate JSON {gpath}: {exc}")
            continue
        gtype, passed, raw_verdict = _classify_gate_payload(payload)
        if gtype == "unknown":
            contract_errors.append(f"unrecognized gate JSON shape: {gpath}")
            continue
        # For sabotage (multiple probes possible), require all supplied sabotage gates to pass
        if gtype in gates:
            gates[gtype]["passed"] = gates[gtype]["passed"] and passed
            gates[gtype]["count"] += 1
            if not passed:
                gates[gtype]["raw_verdict"] = raw_verdict
        else:
            gates[gtype] = {"passed": passed, "raw_verdict": raw_verdict, "count": 1}

    missing_gates = [g for g in required_gates if g not in gates]
    for g in missing_gates:
        contract_errors.append(f"missing required executed mechanical gate: {g}")
    for gname, ginfo in gates.items():
        if not ginfo["passed"]:
            contract_errors.append(f"mechanical gate '{gname}' did not pass ({ginfo['raw_verdict']})")

    # 2. Load and mechanically validate reviewer JSONs
    reviewers_summary: list[dict[str, Any]] = []
    covered_dims: set[str] = set()
    dedup_findings: dict[str, dict[str, Any]] = {}
    new_blocking_by_pass: dict[int, int] = {}
    passes_seen: set[int] = set()

    if not args.reviewer_json:
        contract_errors.append("no --reviewer-json files supplied")

    for rpath in args.reviewer_json or []:
        p = Path(rpath)
        if not p.is_file():
            contract_errors.append(f"reviewer JSON not found: {rpath}")
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as exc:
            contract_errors.append(f"invalid reviewer JSON {rpath}: {exc}")
            continue

        if not isinstance(data, dict):
            contract_errors.append(f"{rpath}: reviewer JSON must be an object")
            continue

        if data.get("schema_version") != SCHEMA_VERSION or data.get("kind") != "dst.reviewer":
            contract_errors.append(
                f"{rpath}: reviewer JSON must have schema_version={SCHEMA_VERSION} and kind='dst.reviewer'"
            )

        rname = str(data.get("reviewer") or "").strip()
        if not rname:
            contract_errors.append(f"{rpath}: missing 'reviewer' identifier")
            rname = p.stem

        pass_num = int(data.get("pass", 1))
        passes_seen.add(pass_num)
        new_blocking_by_pass.setdefault(pass_num, 0)

        verdict = str(data.get("verdict") or "").upper()
        if verdict not in ("PASS", "FAIL"):
            contract_errors.append(f"{rname}: invalid verdict {verdict!r} (expected PASS or FAIL)")

        proof_type = str(data.get("proof_type") or "")
        if proof_type not in ("executed", "read-only", "static-only"):
            contract_errors.append(f"{rname}: invalid proof_type {proof_type!r}")
        if proof_type == "static-only":
            contract_errors.append(f"{rname}: static-only review cannot grant APPROVED")

        commands_run = data.get("commands_run")
        if not isinstance(commands_run, list) or any(not isinstance(c, str) for c in commands_run):
            contract_errors.append(f"{rname}: 'commands_run' must be a list of strings")

        dims = data.get("dimensions_covered")
        if isinstance(dims, list) and dims:
            r_dims = [str(d).strip().lower() for d in dims if str(d).strip()]
            invalid_dims = [d for d in r_dims if d not in VALID_DIMENSIONS]
            if invalid_dims:
                contract_errors.append(f"{rname}: invalid dimensions_covered {invalid_dims}")
        else:
            r_dims = []
            contract_errors.append(f"{rname}: missing 'dimensions_covered' list")
        covered_dims.update(r_dims)

        reviewed_files = data.get("reviewed_files")
        if not isinstance(reviewed_files, list) or not reviewed_files:
            contract_errors.append(f"{rname}: 'reviewed_files' must be a non-empty list of real repository files")
            reviewed_files = []
        else:
            for rf in reviewed_files:
                _, _, err = _validate_repo_file(root, rf, line_cache)
                if err:
                    contract_errors.append(f"{rname}: invalid reviewed_file: {err}")

        findings = data.get("findings")
        if not isinstance(findings, list):
            contract_errors.append(f"{rname}: 'findings' must be a list")
            findings = []

        blocking_count = 0
        for fidx, f in enumerate(findings):
            if not isinstance(f, dict):
                contract_errors.append(f"{rname}: finding[{fidx}] must be an object")
                continue
            sev = str(f.get("severity") or "").lower()
            if sev not in ("blocking", "advisory"):
                contract_errors.append(f"{rname}: finding[{fidx}] invalid severity {sev!r}")
                continue
            title = str(f.get("title") or "").strip()
            evidence = str(f.get("evidence") or "").strip()
            loc_raw = str(f.get("location") or "").strip()
            change_conditions = f.get("change_conditions")
            if not title or not evidence:
                contract_errors.append(f"{rname}: finding[{fidx}] missing title or evidence")
            if change_conditions is not None and not isinstance(change_conditions, str):
                contract_errors.append(f"{rname}: finding[{fidx}] change_conditions must be a string")
            change_conditions_str = change_conditions.strip() if isinstance(change_conditions, str) else ""
            if sev == "blocking" and not change_conditions_str:
                contract_errors.append(f"{rname}: blocking finding[{fidx}] missing non-empty 'change_conditions'")
            canonical_loc, loc_err = _validate_location(root, loc_raw, line_cache)
            if loc_err or canonical_loc is None:
                contract_errors.append(f"{rname}: finding[{fidx}] invalid location: {loc_err}")
                canonical_loc = loc_raw or "<invalid>"

            if sev == "blocking":
                blocking_count += 1

            title_slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
            dedup_key = f"{sev}:{canonical_loc}:{title_slug}"
            if dedup_key not in dedup_findings:
                dedup_findings[dedup_key] = {
                    "severity": sev,
                    "title": title,
                    "location": canonical_loc,
                    "evidence": evidence,
                    "counterevidence": str(f.get("counterevidence") or "").strip(),
                    "change_conditions": change_conditions_str,
                    "remediation": str(f.get("remediation") or "").strip(),
                    "first_pass": pass_num,
                    "reviewers": [rname],
                }
                if sev == "blocking":
                    new_blocking_by_pass[pass_num] = new_blocking_by_pass.get(pass_num, 0) + 1
            else:
                if rname not in dedup_findings[dedup_key]["reviewers"]:
                    dedup_findings[dedup_key]["reviewers"].append(rname)

        sabotage_proposals = data.get("sabotage_proposals")
        if not isinstance(sabotage_proposals, list):
            contract_errors.append(f"{rname}: 'sabotage_proposals' must be a list")
            sabotage_proposals = []
        else:
            needs_sabotage = any(d in ("wiring", "oracle") for d in r_dims)
            if needs_sabotage and not sabotage_proposals:
                contract_errors.append(
                    f"{rname}: covers wiring/oracle and must include at least one sabotage_proposals entry"
                )
            for sidx, sp in enumerate(sabotage_proposals):
                if not isinstance(sp, dict):
                    contract_errors.append(f"{rname}: sabotage_proposals[{sidx}] must be an object")
                    continue
                sdim = str(sp.get("dimension") or "").strip().lower()
                if sdim not in ("wiring", "oracle"):
                    contract_errors.append(
                        f"{rname}: sabotage_proposals[{sidx}] invalid dimension {sdim!r} (expected wiring or oracle)"
                    )
                _, t_err = _validate_location(root, str(sp.get("target") or ""), line_cache)
                if t_err:
                    contract_errors.append(f"{rname}: sabotage_proposals[{sidx}] invalid target: {t_err}")
                if not isinstance(sp.get("mutation"), str) or not sp["mutation"].strip():
                    contract_errors.append(f"{rname}: sabotage_proposals[{sidx}] missing non-empty mutation")

        resolved_questions = data.get("resolved_questions")
        if not isinstance(resolved_questions, list):
            contract_errors.append(f"{rname}: 'resolved_questions' must be a list")
        else:
            for qidx, rq in enumerate(resolved_questions):
                if (
                    not isinstance(rq, dict)
                    or not isinstance(rq.get("question"), str)
                    or not rq["question"].strip()
                    or not isinstance(rq.get("reason_ruled_out"), str)
                    or not rq["reason_ruled_out"].strip()
                ):
                    contract_errors.append(
                        f"{rname}: resolved_questions[{qidx}] must have non-empty 'question' and 'reason_ruled_out'"
                    )

        if blocking_count > 0 and verdict == "PASS":
            contract_errors.append(f"{rname}: reported {blocking_count} blocking finding(s) but verdict is PASS")
        if verdict == "FAIL" and blocking_count == 0:
            contract_errors.append(f"{rname}: verdict is FAIL but reported 0 blocking findings")

        reviewers_summary.append(
            {
                "reviewer": rname,
                "pass": pass_num,
                "dimensions": r_dims,
                "proof_type": proof_type,
                "reviewed_files_count": len(reviewed_files),
                "verdict": verdict,
                "blocking_count": blocking_count,
            }
        )

    # 3. Dimension coverage
    missing_dims = [d for d in required_dims if d not in covered_dims]
    if missing_dims:
        contract_errors.append(f"required audit dimension(s) not covered: {', '.join(missing_dims)}")

    # 4. Working tree cleanliness
    if not args.allow_dirty:
        dirty = _git_dirty_files(root)
        if dirty:
            contract_errors.append(f"working tree is dirty ({len(dirty)} file(s)): {', '.join(dirty[:5])}")

    # 5. Optional coverage ledger closure check
    if getattr(args, "feedback_row", None) and not args.ledger:
        contract_errors.append("--feedback-row requires --ledger")
    if args.ledger:
        lpath = Path(args.ledger)
        if not lpath.is_file():
            contract_errors.append(f"coverage ledger not found: {args.ledger}")
        else:
            lrows = _read_jsonl(lpath)
            open_rows = [r.get("row_id", "?") for r in lrows if r.get("status", "open") == "open"]
            if open_rows:
                contract_errors.append(f"coverage ledger has {len(open_rows)} unclosed open row(s): {', '.join(open_rows[:10])}")
            rows_by_id = {r["row_id"]: r for r in lrows if "row_id" in r}
            for row_id in sorted(set(getattr(args, "feedback_row", None) or [])):
                row = rows_by_id.get(row_id)
                if not row or row.get("kind") != "feedback":
                    contract_errors.append(f"unknown feedback row {row_id!r}")
                elif row.get("status") == "covered" and not str(row.get("coverage_ref") or "").strip():
                    contract_errors.append(f"feedback row {row_id!r} is covered without coverage_ref")
                elif row.get("status") in ("deferred", "not_applicable") and not str(row.get("reason") or "").strip():
                    contract_errors.append(f"feedback row {row_id!r} requires a non-empty reason")
                elif row.get("status") not in ("covered", "deferred", "not_applicable"):
                    contract_errors.append(f"feedback row {row_id!r} is not closed (status={row.get('status')!r})")

    blocking_findings = [f for f in dedup_findings.values() if f["severity"] == "blocking"]
    advisory_findings = [f for f in dedup_findings.values() if f["severity"] == "advisory"]

    sorted_passes = sorted(passes_seen)
    if len(sorted_passes) >= 2 and new_blocking_by_pass.get(sorted_passes[-1], 0) == 0:
        saturation_status = "saturated"
    elif len(sorted_passes) >= 2:
        saturation_status = "new_findings_discovered"
    else:
        saturation_status = "single_pass"

    any_reviewer_fail = any(r["verdict"] != "PASS" for r in reviewers_summary)
    approved = (
        len(contract_errors) == 0
        and len(blocking_findings) == 0
        and not any_reviewer_fail
        and len(reviewers_summary) >= 1
    )
    if approved:
        final_verdict = "APPROVED"
    elif len(blocking_findings) > 0 or any_reviewer_fail:
        final_verdict = "CHANGES_REQUESTED"
    else:
        final_verdict = "BLOCKED"

    summary = _envelope(
        "dst.reconcile",
        ok=approved,
        verdict=final_verdict,
        repo=str(root),
        passes_evaluated=len(sorted_passes),
        new_blocking_by_pass={str(k): v for k, v in sorted(new_blocking_by_pass.items())},
        saturation_status=saturation_status,
        dimensions_covered=sorted(covered_dims),
        missing_dimensions=missing_dims,
        gates=gates,
        missing_gates=missing_gates,
        reviewers=reviewers_summary,
        blocking_findings=blocking_findings,
        advisory_findings=advisory_findings,
        contract_errors=contract_errors,
    )

    md = _render_reconcile_markdown(summary)
    if args.out_md:
        out_path = Path(args.out_md)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")

    if args.format == "json":
        print(json.dumps(summary, indent=2))
    else:
        print(md, end="")

    return 0 if final_verdict == "APPROVED" else 1


def main() -> int:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--repo", type=Path, default=argparse.SUPPRESS, help="Target repository path")
    shared.add_argument("--format", choices=["markdown", "json"], default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    sub = parser.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("state-paths", parents=[shared], help="Print external persistent & temporary storage paths and staleness status")
    p_st.add_argument("--mkdir", action="store_true", help="Create the external directories if missing")

    p_pre = sub.add_parser("preflight", parents=[shared], help="Check environment/baseline and compute dynamic reviewer tier (S/M/L)")
    p_pre.add_argument("--sim-dir", required=True, help="Relative path to simulation harness directory")
    p_pre.add_argument("--prod-dir", action="append", help="Optional explicit production package directories")
    p_pre.add_argument("--run-cmd", default=None, help="Optional baseline DST command to verify passes before auditing")
    p_pre.add_argument("--usable-slots", type=int, default=3, help="Max concurrent subagent slots supported by host (default: 3)")
    p_pre.add_argument("--subagents-available", default="true", choices=["true", "false"], help="Whether independent subagent spawning is available")
    p_pre.add_argument("--scope-mode", default="full", choices=["full", "incremental"], help="Full audit vs focused incremental PR/wave audit")
    p_pre.add_argument("--use-worktree", action="store_true", help="Plan isolated git worktree sabotage (allows dirty main tree)")
    p_pre.add_argument("--timeout", type=int, default=300, help="Baseline command timeout in seconds")

    p_imp = sub.add_parser("imports", parents=[shared], help="Verify sim_dir genuinely imports/calls production packages")
    p_imp.add_argument("--sim-dir", required=True, help="Relative path to simulation harness directory")
    p_imp.add_argument("--prod-dir", action="append", help="Optional explicit production package directories")
    p_imp.add_argument("--min-prod-packages", type=int, default=1, help="Minimum distinct production packages referenced")

    p_det = sub.add_parser("determinism", parents=[shared], help="Run same seed twice and verify byte-identical digest/output")
    p_det.add_argument("--run-cmd", required=True, help="Shell command for one fixed seed (optional {report} placeholder)")
    p_det.add_argument("--timeout", type=int, default=300, help="Timeout per run in seconds")

    p_tel = sub.add_parser("telemetry", parents=[shared], help="Validate Armed-vs-Fired, never!, lifecycle funnel, and required-suite gates from v2 dst.report JSON/JSONL")
    p_tel.add_argument("--report-json", required=True, help="Path to simulation v2 dst.report JSON (single, batch with seeds, or multi-suite JSONL)")
    p_tel.add_argument("--require-fault", action="append", help="Fault name that must have fired > 0 in the report (repeatable or comma-separated)")
    p_tel.add_argument("--require-oracle", action="append", help="Oracle/invariant name that must have checks > 0 (repeatable or comma-separated)")
    p_tel.add_argument("--require-funnel-nonzero", action="append", help="Lifecycle funnel stage key that must be > 0 (repeatable or comma-separated)")
    p_tel.add_argument("--require-suite", action="append", help="Suite name that must appear in report suite telemetry (repeatable or comma-separated)")
    p_tel.add_argument("--min-suites", type=int, default=0, help="Minimum distinct suites required in report telemetry")
    p_tel.add_argument("--min-co-occurring", type=int, default=0, help="Min seeds where required faults (or any >=2 faults) co-occurred")

    p_sab = sub.add_parser("sabotage", parents=[shared], help="Run DST against a prod mutation, verify compile + failure, and revert/clean up")
    p_sab.add_argument("--run-cmd", required=True, help="DST command expected to fail under mutation")
    p_sab.add_argument("--build-cmd", default=None, help="Optional build-only command expected to SUCCEED before running DST")
    p_sab.add_argument("--expect-pattern", default=None, help="Optional regex that failure output must match (e.g. Oracle invariant name)")
    p_sab.add_argument("--sim-dir", default=None, help="Optional sim directory to reject sim-only mutations")
    p_sab.add_argument("--worktree", action="store_true", help="Run mutation inside an isolated temporary git worktree (never touches main worktree)")
    p_sab.add_argument("--patch-file", default=None, help="Unified diff patch file to apply when using --worktree")
    p_sab.add_argument("--target-file", action="append", help="Restrict in-place mode to specific relative file(s); refuse if other files are dirty")
    p_sab.add_argument("--timeout", type=int, default=300, help="Timeout per command in seconds")

    p_led = sub.add_parser("ledger", parents=[shared], help="Initialize, close, or verify explicit closure of coverage_ledger.jsonl")
    p_led.add_argument("--action", choices=["init", "close", "check"], required=True)
    p_led.add_argument("--ledger", default=None, help="Explicit path to coverage_ledger.jsonl (defaults to external persistent path)")
    p_led.add_argument("--audit-json", default=None, help="audit_nondeterminism.py --format json output (for init)")
    p_led.add_argument("--bugfixes-json", default=None, help="mine_bugfixes.py --format json output (for init)")
    p_led.add_argument("--feedback-json", default=None, help="External bug/review findings JSON (for init)")
    p_led.add_argument("--row-id", default=None, help="Ledger row ID to close (for close)")
    p_led.add_argument("--status", choices=["covered", "deferred", "not_applicable"], default=None, help="Closure status (for close)")
    p_led.add_argument("--coverage-ref", default=None, help="Coverage reference for status=covered (for close)")
    p_led.add_argument("--reason", default=None, help="Concrete reason for deferred/not_applicable (for close)")
    p_led.add_argument("--gap-type", action="append", choices=sorted(VALID_GAP_TYPES), help="Gap type(s) addressed (for close, repeatable)")
    p_led.add_argument("--primitive", action="append", help="Generalized fault/op/oracle primitive(s) added (for close, repeatable)")
    p_led.add_argument("--min-bugfix-score", type=int, default=3, help="Minimum bugfix signal score to seed into ledger (default: 3)")

    p_exc = sub.add_parser("exclusions", parents=[shared], help="Add or check version-anchored entries in exclusions.json")
    p_exc.add_argument("--action", choices=["add", "check"], required=True)
    p_exc.add_argument("--exclusions", default=None, help="Explicit path to exclusions.json (defaults to external persistent path)")
    p_exc.add_argument("--id", default=None, help="Unique exclusion identifier (for add)")
    p_exc.add_argument("--file", default=None, help="Repo-relative file path to anchor via SHA-256 (for add)")
    p_exc.add_argument("--reason", default=None, help="Concrete justification for excluding this file/item (for add)")

    p_rec = sub.add_parser("reconcile", parents=[shared], help="Mechanically validate reviewer JSONs, locations, gates, and project final verdict")
    p_rec.add_argument("--reviewer-json", action="append", required=True, help="Path to a reviewer JSON result (repeatable)")
    p_rec.add_argument("--gate-json", action="append", help="Path to a mechanical gate JSON output (imports/determinism/telemetry/sabotage/preflight)")
    p_rec.add_argument("--ledger", default=None, help="Optional coverage_ledger.jsonl to enforce 0 open seed rows")
    p_rec.add_argument("--feedback-row", action="append", help="Scoped feedback row ID(s) that must be closed in --ledger (repeatable)")
    p_rec.add_argument("--required-dimensions", default="wiring,faults,oracle", help="Comma-separated dimensions that must be covered")
    p_rec.add_argument("--required-gates", default="imports,determinism,telemetry,sabotage", help="Comma-separated mechanical gates required for APPROVED")
    p_rec.add_argument("--allow-dirty", action="store_true", help="Allow uncommitted files in working tree")
    p_rec.add_argument("--out-md", default=None, help="Optional path to write deterministic Markdown report projection")

    args = parser.parse_args()
    if args.command == "state-paths":
        return cmd_state_paths(args)
    if args.command == "preflight":
        return cmd_preflight(args)
    if args.command == "imports":
        return cmd_imports(args)
    if args.command == "determinism":
        return cmd_determinism(args)
    if args.command == "telemetry":
        return cmd_telemetry(args)
    if args.command == "sabotage":
        return cmd_sabotage(args)
    if args.command == "ledger":
        return cmd_ledger(args)
    if args.command == "exclusions":
        return cmd_exclusions(args)
    if args.command == "reconcile":
        return cmd_reconcile(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
