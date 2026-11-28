#!/usr/bin/env python3
"""Zero-intrusion polyglot scanner for nondeterminism leaks and dual-write crash windows.

Supports Rust, Go, TypeScript/JavaScript, and Python using only the Python standard library.
Never writes files inside the target repository.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable

LANG_EXTENSIONS: dict[str, str] = {
    ".rs": "rust",
    ".go": "go",
    ".ts": "ts",
    ".tsx": "ts",
    ".mts": "ts",
    ".cts": "ts",
    ".js": "ts",
    ".jsx": "ts",
    ".mjs": "ts",
    ".cjs": "ts",
    ".py": "python",
}

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".local",
    ".next",
    ".nuxt",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "vendor",
    "third_party",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "coverage",
    "website",
    "docs",
    "examples",
}

TEST_DIR_NAMES = {"tests", "test", "__tests__", "testdata", "fixtures", "benches", "sim"}


@dataclass(frozen=True)
class Rule:
    language: str
    category: str
    rule_id: str
    pattern: re.Pattern[str]
    message: str


def _c(expr: str) -> re.Pattern[str]:
    return re.compile(expr)


RULES: tuple[Rule, ...] = (
    # --- Rust ---
    Rule("rust", "wall_clock", "rust.system_time", _c(r"\b(?:std::time::)?SystemTime::now\s*\("), "Direct wall-clock read; inject a Clock trait"),
    Rule("rust", "wall_clock", "rust.instant_now", _c(r"(?<!tokio::time::)\b(?:std::time::)?Instant::now\s*\("), "Direct OS monotonic clock read; use virtual clock or tokio::time::Instant"),
    Rule("rust", "wall_clock", "rust.chrono_now", _c(r"\b(?:Utc|Local)::now\s*\("), "Direct chrono wall-clock read; inject Clock"),
    Rule("rust", "wall_clock", "rust.thread_sleep", _c(r"\b(?:std::)?thread::sleep\s*\("), "Blocking OS thread sleep bypasses virtual time"),
    Rule("rust", "rng_and_order", "rust.os_rng", _c(r"\b(?:OsRng|thread_rng\s*\(|rand::random\b|rand::rng\s*\()"), "Unseeded host entropy; derive from injected IdGen/Rng"),
    Rule("rust", "rng_and_order", "rust.uuid_v4", _c(r"\bUuid::new_v4\s*\("), "Random UUID leaks host entropy; inject IdGen"),
    Rule("rust", "rng_and_order", "rust.hashmap_new", _c(r"\bHashMap::(?:new|with_capacity)\s*\("), "Randomized HashMap iteration order can break determinism if iterated for output/scheduling"),
    Rule("rust", "external_io", "rust.process_command", _c(r"\b(?:std::process::|tokio::process::)?Command::new\s*\("), "Direct OS subprocess spawn; route through fail-closed CommandRunner"),
    Rule("rust", "external_io", "rust.raw_tcp", _c(r"\b(?:std::net|tokio::net)::(?:TcpStream|TcpListener|UdpSocket)::(?:connect|bind)\s*\("), "Direct OS socket call; inject transport connector/listener seam"),
    Rule("rust", "global_state", "rust.global_mutable", _c(r"\bstatic\s+(?:mut\b|[A-Z0-9_]+\s*:\s*(?:OnceLock|LazyLock|Lazy|Mutex|RwLock|Atomic))"), "Process-global mutable state breaks parallel/isolated simulation worlds"),
    Rule("rust", "background_thread", "rust.thread_spawn", _c(r"\b(?:std::)?thread::(?:spawn|Builder::new)\b"), "Uncontrolled OS background thread races virtual time"),
    # --- Go ---
    Rule("go", "wall_clock", "go.time_now", _c(r"\btime\.(?:Now|Since|Until)\s*\("), "Direct wall-clock read; inject Clock interface"),
    Rule("go", "wall_clock", "go.time_sleep", _c(r"\btime\.(?:Sleep|After|NewTimer|NewTicker)\s*\("), "Direct timer/sleep; use virtual clock or testing/synctest"),
    Rule("go", "rng_and_order", "go.global_rand", _c(r"\b(?:math/rand|rand\.(?:Int|Intn|Int63|Float64|Read)|crypto/rand|uuid\.New\s*\()"), "Unseeded or global RNG/UUID; inject seeded source"),
    Rule("go", "external_io", "go.exec_command", _c(r"\bexec\.Command(?:Context)?\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("go", "external_io", "go.net_dial", _c(r"\b(?:net\.(?:Dial|DialTimeout|Listen)|http\.(?:Get|Post|DefaultClient))\b"), "Direct OS network call; inject dialer/HTTP transport"),
    Rule("go", "global_state", "go.package_mutex", _c(r"^\s*var\s+\w+\s+(?:sync\.(?:Mutex|RWMutex|Once|Map)|atomic\.)"), "Package-level mutable state leaks across simulation runs"),
    # --- TypeScript / JavaScript ---
    Rule("ts", "wall_clock", "ts.date_now", _c(r"\b(?:Date\.now\s*\(|new\s+Date\s*\(\s*\)|performance\.now\s*\()"), "Direct wall-clock read; inject Clock"),
    Rule("ts", "wall_clock", "ts.raw_timer", _c(r"\b(?:setTimeout|setInterval)\s*\("), "Direct timer; route through virtual scheduler/clock"),
    Rule("ts", "rng_and_order", "ts.math_random", _c(r"\b(?:Math\.random\s*\(|crypto\.randomUUID\s*\(|randomBytes\s*\()"), "Unseeded entropy; inject seeded PRNG/IdGen"),
    Rule("ts", "external_io", "ts.child_process", _c(r"\b(?:child_process|execFile|execSync|spawnSync|\bspawn\s*\()"), "Direct OS subprocess; route through fail-closed CommandRunner"),
    Rule("ts", "external_io", "ts.raw_fetch", _c(r"\b(?:fetch\s*\(|new\s+WebSocket\s*\(|net\.createConnection\s*\()"), "Direct network I/O; inject transport seam"),
    # --- Python ---
    Rule("python", "wall_clock", "py.time_now", _c(r"\b(?:time\.(?:time|monotonic|perf_counter|sleep)\s*\(|datetime\.(?:now|utcnow)\s*\()"), "Direct wall-clock or sleep; inject Clock"),
    Rule("python", "rng_and_order", "py.random_uuid", _c(r"\b(?:random\.(?:random|randint|choice|shuffle|uniform)\s*\(|uuid\.uuid4\s*\(|os\.urandom\s*\()"), "Global/OS randomness; pass explicit random.Random(seed)"),
    Rule("python", "external_io", "py.subprocess", _c(r"\b(?:subprocess\.(?:run|Popen|check_output|check_call)|os\.system)\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("python", "external_io", "py.raw_http", _c(r"\b(?:urllib\.request\.urlopen|requests\.(?:get|post|put|delete|request)|httpx\.)"), "Direct network call; inject HTTP transport seam"),
    Rule("python", "global_state", "py.global_keyword", _c(r"^\s*global\s+\w+"), "Module-global mutable state breaks isolated simulations"),
)

# Heuristic patterns for dual-write crash windows (external side-effect + local DB commit in same file/window)
EXTERNAL_SIDE_EFFECT_RE = _c(
    r"\b(?:Command::new|exec\.Command|subprocess\.|spawn\s*\(|fetch\s*\(|http\.|send_request|"
    r"create_pr|merge_pr|git_push|push_branch|terminal\.run|terminal\.send|write_file|rename)\b"
)
LOCAL_COMMIT_RE = _c(
    r"\b(?:commit\s*\(|execute\s*\(|INSERT\s+INTO|UPDATE\s+\w+\s+SET|BEGIN\s+IMMEDIATE|"
    r"tx\.commit|save_state|persist|flush_outbox)\b"
)


@dataclass
class Finding:
    file: str
    line: int
    language: str
    category: str
    rule_id: str
    snippet: str
    message: str


@dataclass
class DualWriteCandidate:
    file: str
    external_line: int
    external_snippet: str
    commit_line: int
    commit_snippet: str


def detect_languages(root: Path) -> list[str]:
    found: set[str] = set()
    if (root / "Cargo.toml").is_file():
        found.add("rust")
    if (root / "go.mod").is_file():
        found.add("go")
    if (root / "package.json").is_file() or (root / "tsconfig.json").is_file():
        found.add("ts")
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file() or (root / "requirements.txt").is_file():
        found.add("python")
    if not found:
        for path in iter_source_files(root, include_tests=False, scopes=None):
            lang = LANG_EXTENSIONS.get(path.suffix.lower())
            if lang:
                found.add(lang)
                if len(found) >= 4:
                    break
    return sorted(found)


def is_test_path(rel: Path) -> bool:
    parts = set(rel.parts[:-1])
    if parts & TEST_DIR_NAMES:
        return True
    name = rel.name.lower()
    if (
        name.endswith("_test.go")
        or name.endswith("_test.rs")
        or name.endswith(".test.ts")
        or name.endswith(".spec.ts")
        or name.endswith(".test.tsx")
        or name.endswith(".spec.tsx")
        or name.endswith(".test.js")
        or name.endswith(".spec.js")
        or name.startswith("test_")
        or name.endswith("_test.py")
    ):
        return True
    return False


def iter_source_files(root: Path, include_tests: bool, scopes: list[str] | None) -> Iterable[Path]:
    scan_roots = [root / s for s in scopes] if scopes else [root]
    for base in scan_roots:
        if not base.exists():
            continue
        if base.is_file():
            if base.suffix.lower() in LANG_EXTENSIONS:
                yield base
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            rel_dir = Path(dirpath).relative_to(root)
            pruned = []
            for d in sorted(dirnames):
                if d in SKIP_DIRS or d.startswith("."):
                    continue
                if not include_tests and d in TEST_DIR_NAMES:
                    continue
                pruned.append(d)
            dirnames[:] = pruned
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                if full.suffix.lower() not in LANG_EXTENSIONS:
                    continue
                rel = rel_dir / fname if str(rel_dir) != "." else Path(fname)
                if not include_tests and is_test_path(rel):
                    continue
                yield full


def strip_rust_cfg_test(lines: list[str]) -> list[tuple[int, str]]:
    """Drop trailing #[cfg(test)] mod tests { ... } blocks so production scan stays clean."""
    out: list[tuple[int, str]] = []
    in_cfg_test = False
    brace_depth = 0
    saw_brace = False
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not in_cfg_test and re.match(r"^#\[cfg\([^)]*\btest\b[^)]*\)\]", stripped):
            in_cfg_test = True
            brace_depth = 0
            saw_brace = False
            continue
        if in_cfg_test:
            opens = line.count("{")
            closes = line.count("}")
            if opens:
                saw_brace = True
            brace_depth += opens - closes
            if saw_brace and brace_depth <= 0:
                in_cfg_test = False
            elif not saw_brace and stripped.endswith(";"):
                in_cfg_test = False
            continue
        out.append((idx, line))
    return out


def is_comment_line(lang: str, line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if lang == "python":
        return s.startswith("#")
    return s.startswith("//") or s.startswith("/*") or s.startswith("*")


def scan_repo(
    root: Path,
    languages: list[str] | None,
    scopes: list[str] | None,
    include_tests: bool,
    max_per_category: int,
    max_dual_writes: int = 100,
) -> dict:
    detected = languages if languages else detect_languages(root)
    active_rules = [r for r in RULES if r.language in detected]

    findings: list[Finding] = []
    dual_writes: list[DualWriteCandidate] = []
    files_scanned = 0

    for path in iter_source_files(root, include_tests=include_tests, scopes=scopes):
        lang = LANG_EXTENSIONS[path.suffix.lower()]
        if lang not in detected:
            continue
        files_scanned += 1
        rel = str(path.relative_to(root))
        try:
            raw_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue

        indexed = strip_rust_cfg_test(raw_lines) if (lang == "rust" and not include_tests) else list(enumerate(raw_lines, start=1))

        ext_hits: list[tuple[int, str]] = []
        commit_hits: list[tuple[int, str]] = []

        for lineno, line in indexed:
            if is_comment_line(lang, line):
                continue
            for rule in active_rules:
                if rule.language != lang:
                    continue
                if rule.pattern.search(line):
                    findings.append(
                        Finding(
                            file=rel,
                            line=lineno,
                            language=lang,
                            category=rule.category,
                            rule_id=rule.rule_id,
                            snippet=line.strip()[:140],
                            message=rule.message,
                        )
                    )
            if EXTERNAL_SIDE_EFFECT_RE.search(line):
                ext_hits.append((lineno, line.strip()[:120]))
            if LOCAL_COMMIT_RE.search(line):
                commit_hits.append((lineno, line.strip()[:120]))

        # Detect all distinct external side-effects with a nearby local DB commit within 45 lines
        if ext_hits and commit_hits:
            seen_pairs: set[tuple[int, int]] = set()
            for el, es in ext_hits:
                closest_commit: tuple[int, int, str] | None = None
                for cl, cs in commit_hits:
                    dist = abs(cl - el)
                    if 0 < dist <= 45:
                        if closest_commit is None or dist < closest_commit[0]:
                            closest_commit = (dist, cl, cs)
                if closest_commit is not None:
                    _, cl, cs = closest_commit
                    pair_key = (el, cl)
                    if pair_key not in seen_pairs:
                        seen_pairs.add(pair_key)
                        dual_writes.append(DualWriteCandidate(rel, el, es, cl, cs))

    by_category: dict[str, list[Finding]] = {}
    for f in findings:
        by_category.setdefault(f.category, []).append(f)

    summary_counts = {cat: len(items) for cat, items in sorted(by_category.items())}
    truncated_findings = {
        cat: [asdict(item) for item in items[:max_per_category]]
        for cat, items in sorted(by_category.items())
    }

    return {
        "repo": str(root),
        "languages": detected,
        "scopes": scopes or ["."],
        "files_scanned": files_scanned,
        "total_findings": len(findings),
        "counts_by_category": summary_counts,
        "findings_by_category": truncated_findings,
        "dual_write_candidates": [asdict(dw) for dw in dual_writes[:max_dual_writes]],
        "total_dual_write_candidates": len(dual_writes),
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# Nondeterminism & Seam Audit (`{Path(report['repo']).name}`)",
        "",
        f"- Languages: `{', '.join(report['languages']) or 'none'}`",
        f"- Scopes: `{', '.join(report['scopes'])}`",
        f"- Production source files scanned: `{report['files_scanned']}`",
        f"- Total findings: `{report['total_findings']}`",
        f"- Dual-write crash window candidates: `{report['total_dual_write_candidates']}`",
        "",
    ]
    if report["counts_by_category"]:
        lines.append("## Summary by Category")
        for cat, count in report["counts_by_category"].items():
            lines.append(f"- `{cat}`: {count}")
        lines.append("")

    for cat, items in report["findings_by_category"].items():
        total = report["counts_by_category"][cat]
        lines.append(f"## {cat} (showing {len(items)} / {total})")
        for item in items:
            lines.append(f"- `{item['file']}:{item['line']}` (`{item['rule_id']}`): `{item['snippet']}`")
        lines.append("")

    if report["dual_write_candidates"]:
        lines.append(f"## Dual-Write Crash Window Candidates (showing {len(report['dual_write_candidates'])} / {report['total_dual_write_candidates']})")
        for dw in report["dual_write_candidates"]:
            lines.append(
                f"- `{dw['file']}`: external L{dw['external_line']} (`{dw['external_snippet']}`) <-> commit L{dw['commit_line']} (`{dw['commit_snippet']}`)"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path (default: cwd)")
    parser.add_argument("--lang", action="append", choices=["rust", "go", "ts", "python"], help="Limit to specific language(s)")
    parser.add_argument("--scope", action="append", help="Relative subdirectory or file path(s) to scan")
    parser.add_argument("--include-tests", action="store_true", help="Include test files and Rust #[cfg(test)] blocks")
    parser.add_argument("--max-per-category", type=int, default=25, help="Max findings displayed per category (default: 25)")
    parser.add_argument("--max-dual-writes", type=int, default=100, help="Max dual-write candidates displayed (default: 100)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--strict-categories", help="Comma-separated categories that must have 0 findings (exit code 1 otherwise)")
    args = parser.parse_args()

    root = args.repo.resolve()
    if not root.is_dir():
        print(f"Error: repository directory not found: {root}", file=sys.stderr)
        return 2

    report = scan_repo(
        root=root,
        languages=args.lang,
        scopes=args.scope,
        include_tests=args.include_tests,
        max_per_category=args.max_per_category,
        max_dual_writes=args.max_dual_writes,
    )

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))

    if args.strict_categories:
        strict = {c.strip() for c in args.strict_categories.split(",") if c.strip()}
        violated = {c: report["counts_by_category"].get(c, 0) for c in strict if report["counts_by_category"].get(c, 0) > 0}
        if violated:
            print(f"Strict nondeterminism gate failed: {violated}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
