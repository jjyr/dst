#!/usr/bin/env python3
"""Zero-intrusion Git history bugfix miner with strict production-code filtering.

Drops commits that touch zero production source files (docs, websites, assets,
configs, lockfiles, CI, test-only commits) and strips non-code hunks from diffs
before handing compact results to an agent.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PROD_CODE_EXTS = {
    ".rs", ".go", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs",
    ".py", ".java", ".kt", ".kts", ".scala", ".swift", ".c", ".cc", ".cpp", ".cxx",
    ".h", ".hpp", ".hh", ".zig", ".cs", ".rb", ".ex", ".exs", ".php", ".sql",
}

NON_PROD_DIRS = {
    "docs", "doc", "website", "site", "web-docs", "examples", "example",
    "benchmarks", "benches", "bench", "fixtures", "testdata", "tests", "test", "spec",
    "__tests__", "e2e", "acceptance", ".github", ".circleci", "sim", "dst",
}

TEST_FILE_PATTERNS = (
    re.compile(r"(?:^|/)test_[^/]+\.(?:py|c|cc|cpp|cxx|zig|rb)$", re.I),
    re.compile(r"(?:^|/)[^/]+_test\.(?:go|rs|py|ts|js|c|cc|cpp|cxx|zig|rb|exs|php)$", re.I),
    re.compile(r"(?:^|/)[^/]+_spec\.rb$", re.I),
    re.compile(r"(?:^|/)[^/]+\.(?:test|spec)\.[cm]?[jt]sx?$", re.I),
    re.compile(r"(?:^|/)tests?\.rs$", re.I),
    re.compile(r"(?:^|/)tests?/", re.I),
    re.compile(r"(?:^|/)(?:Test[^/]+|[^/]+(?:Tests?|IT|Spec|Suite))\.(?:java|kt|kts|scala|cs|swift|php)$"),
)

NON_FIX_PREFIX_RE = re.compile(r"^(?:test|tests|docs|doc|chore|style|ci|build|perf)(?:\([^)]*\))?!?:", re.I)

BUGFIX_SUBJECT_RE = re.compile(
    r"(?:^fix(?:\([^)]*\))?!?:|\b(?:fix(?:es|ed)?|bug|race|crash|panic|hang|deadlock|"
    r"leak|stale|corrupt|retry|recover(?:y)?|conflict|revert|regression|prevent|"
    r"harden|avoid|guard|drop(?:ped)?|stuck|orphan|flak(?:y|e)|timeout|out-of-order)\b)",
    re.IGNORECASE,
)

# Failure-mode signal tags and weights for ranking DST-relevant bugs
SIGNAL_RULES: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    ("concurrency_race", 4, re.compile(r"\b(?:race|concurrent|lock|mutex|deadlock|reentr|interleav|atomic|stale)\b", re.I)),
    ("crash_recovery", 4, re.compile(r"\b(?:crash|recover|restart|bounce|orphan|stuck|wedg|partial|truncat|durab|fsync|journal|wal)\b", re.I)),
    ("network_sync", 4, re.compile(r"\b(?:reconnect|partition|offline|outbox|sync|push|refresh|timeout|keepalive|eof|rst|blackhole|mux|stream)\b", re.I)),
    ("ordering_consistency", 4, re.compile(r"\b(?:monotonic|order|out-of-order|cursor|revision|conflict|idempoten|duplicate|replay|ryw|converg|evict)\b", re.I)),
    ("clock_time", 3, re.compile(r"\b(?:clock|skew|jump|ntp|timestamp|ttl|expir|grace|backoff|debounce|schedule|cron)\b", re.I)),
    ("storage_fault", 3, re.compile(r"\b(?:sqlite|busy|ioerr|rollback|transaction|corrupt|foreign.key|schema)\b", re.I)),
    ("auth_security", 3, re.compile(r"\b(?:auth|revoke|pair|token|secret|encrypt|vault|permission)\b", re.I)),
    ("resource_lifecycle", 2, re.compile(r"\b(?:leak|close|cleanup|reclaim|kill|pty|slot|cap|budget|queue)\b", re.I)),
)

# Down-weight purely cosmetic UI fixes unless they also hit sync/state signals
UI_COSMETIC_RE = re.compile(
    r"\b(?:padding|margin|color|font|tooltip|hover|css|layout|align|icon|copy|typo|label|spacing|border|width|height)\b",
    re.I,
)


def is_prod_code_file(rel_path: str, include_scripts: bool = False) -> bool:
    p = Path(rel_path)
    ext = p.suffix.lower()
    if ext not in PROD_CODE_EXTS:
        return False
    parts = [part.lower() for part in p.parts[:-1]]
    if any(part in NON_PROD_DIRS for part in parts):
        return False
    if not include_scripts and parts and parts[0] == "scripts":
        return False
    if any(rx.search(rel_path) for rx in TEST_FILE_PATTERNS):
        return False
    return True


def git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout


def extract_filtered_diff(repo: Path, sha: str, prod_files: list[str], max_diff_lines: int) -> str:
    if max_diff_lines <= 0 or not prod_files:
        return ""
    raw = git(repo, "show", "--format=", "--unified=2", sha, "--", *prod_files)
    kept: list[str] = []
    for line in raw.splitlines():
        if line.startswith(("diff --git ", "@@ ", "+", "-")) and not line.startswith(("+++ ", "--- ")):
            kept.append(line[:180])
            if len(kept) >= max_diff_lines:
                kept.append("... (truncated)")
                break
    return "\n".join(kept)


def mine_bugfixes(
    repo: Path,
    target: int,
    max_scan: int,
    diff_top: int,
    since: str | None,
    include_scripts: bool,
    all_commits: bool,
    max_diff_lines: int,
) -> dict:
    cmd = [
        "log",
        "--no-merges",
        f"-n{max_scan}",
        "--format=%x1e%H%x1f%ad%x1f%s%x1f%b%x1f",
        "--date=short",
        "--name-only",
    ]
    if since:
        cmd.insert(1, f"{since}..HEAD")
    raw = git(repo, *cmd)

    scanned = 0
    dropped_non_bugfix = 0
    dropped_non_code = 0
    candidates: list[dict] = []

    for record in raw.split("\x1e"):
        record = record.strip()
        if not record:
            continue
        fields = record.split("\x1f")
        if len(fields) < 5:
            continue
        sha, date_str, subject, body, files_blob = fields[0], fields[1], fields[2].strip(), fields[3].strip(), fields[4]
        scanned += 1

        if not all_commits and (
            NON_FIX_PREFIX_RE.search(subject) or not BUGFIX_SUBJECT_RE.search(subject)
        ):
            dropped_non_bugfix += 1
            continue

        all_files = [f.strip() for f in files_blob.splitlines() if f.strip()]
        prod_files = [f for f in all_files if is_prod_code_file(f, include_scripts=include_scripts)]
        if not prod_files:
            dropped_non_code += 1
            continue

        text_blob = f"{subject}\n{body}\n{' '.join(prod_files)}"
        tags: list[str] = []
        score = 1
        for tag, weight, rx in SIGNAL_RULES:
            if rx.search(text_blob):
                tags.append(tag)
                score += weight
        if UI_COSMETIC_RE.search(subject) and not tags:
            score -= 2
        if len(prod_files) >= 2:
            score += 1

        candidates.append(
            {
                "sha": sha[:10],
                "full_sha": sha,
                "date": date_str,
                "subject": subject,
                "body": "\n".join(line.strip() for line in body.splitlines() if line.strip())[:300],
                "prod_files": prod_files,
                "dropped_files_count": len(all_files) - len(prod_files),
                "signals": tags,
                "score": score,
            }
        )
        if len(candidates) >= target:
            break

    candidates.sort(key=lambda c: (-c["score"], c["date"]), reverse=False)

    for idx, item in enumerate(candidates):
        if idx < diff_top and max_diff_lines > 0:
            item["diff_preview"] = extract_filtered_diff(
                repo, item["full_sha"], item["prod_files"], max_diff_lines=max_diff_lines
            )
        else:
            item["diff_preview"] = ""
        item.pop("full_sha", None)

    return {
        "schema_version": 2,
        "kind": "dst.bugfixes",
        "ok": True,
        "verdict": "PASS",
        "repo": str(repo),
        "target_filtered": target,
        "max_scan": max_scan,
        "commits_scanned": scanned,
        "dropped_non_bugfix": dropped_non_bugfix,
        "dropped_non_code_only": dropped_non_code,
        "code_bugfixes_found": len(candidates),
        "returned": len(candidates),
        "diff_previews_included": min(len(candidates), diff_top) if max_diff_lines > 0 else 0,
        "commits": candidates,
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# Production Bugfix Mining (`{Path(report['repo']).name}`)",
        "",
        f"- Target filtered production-code bugfixes: `{report['target_filtered']}` (scanned `{report['commits_scanned']}` / max `{report['max_scan']}` commits)",
        f"- Dropped (non-bugfix): `{report['dropped_non_bugfix']}`",
        f"- Dropped (no production code files touched): `{report['dropped_non_code_only']}`",
        f"- Filtered production-code bugfixes returned: `{report['returned']}` (with prod-only diff previews on top `{report['diff_previews_included']}`)",
        "",
        "Each entry below includes ONLY filtered production source files and production code diff hunks.",
        "",
    ]
    for idx, c in enumerate(report["commits"], start=1):
        sig = ", ".join(c["signals"]) if c["signals"] else "general_bugfix"
        lines.append(f"## {idx}. `{c['sha']}` ({c['date']}, score={c['score']}, signals: {sig})")
        lines.append(f"**{c['subject']}**")
        if c["body"]:
            lines.append(f"> {c['body']}")
        files_str = ", ".join(f"`{f}`" for f in c["prod_files"][:8])
        if len(c["prod_files"]) > 8:
            files_str += f" (+{len(c['prod_files']) - 8} more)"
        extra = f" *(filtered out {c['dropped_files_count']} non-prod files)*" if c["dropped_files_count"] else ""
        lines.append(f"- Prod files: {files_str}{extra}")
        if c.get("diff_preview"):
            lines.append("```diff")
            lines.append(c["diff_preview"])
            lines.append("```")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target git repository (default: cwd)")
    parser.add_argument("--limit", type=int, default=100, help="Target number of filtered production-code bugfixes to return (default: 100)")
    parser.add_argument("--max-scan", type=int, default=1500, help="Maximum raw git commits to walk while collecting filtered bugfixes (default: 1500)")
    parser.add_argument("--diff-top", type=int, default=25, help="Include prod-only diff previews for top N scored commits (default: 25)")
    parser.add_argument("--since", default=None, help="Optional base git ref/tag (inspect <since>..HEAD)")
    parser.add_argument("--include-scripts", action="store_true", help="Include scripts/ files as production code")
    parser.add_argument("--all-commits", action="store_true", help="Do not filter by bugfix commit message keywords (still filters by prod code files)")
    parser.add_argument("--diff-lines", type=int, default=16, help="Max prod diff lines per top commit (0 to omit, default: 16)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    args = parser.parse_args()

    root = args.repo.resolve()
    try:
        report = mine_bugfixes(
            repo=root,
            target=args.limit,
            max_scan=args.max_scan,
            diff_top=args.diff_top,
            since=args.since,
            include_scripts=args.include_scripts,
            all_commits=args.all_commits,
            max_diff_lines=args.diff_lines,
        )
    except subprocess.CalledProcessError as err:
        print(f"git error: {err.stderr.strip()}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
