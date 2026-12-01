#!/usr/bin/env python3
"""Sync canonical scripts/ and references/ into self-contained skill directories.

Eliminates out-of-directory symlinks under skills/ so `npx skills add` installs
cleanly with zero symlink warnings across Linux, macOS, and Windows while keeping
root scripts/ and references/ as the single source of truth.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKILL_MANIFEST: dict[str, dict[str, list[str]]] = {
    "dst": {
        "scripts": [
            "audit_nondeterminism.py",
            "mine_bugfixes.py",
            "verify_dst.py",
            "triage_seed.py",
        ],
        "references": ["principles.md", "protocol.md"],
    },
    "dst-mine": {
        "scripts": [
            "audit_nondeterminism.py",
            "mine_bugfixes.py",
            "verify_dst.py",
        ],
        "references": ["principles.md", "protocol.md"],
    },
    "dst-build": {
        "scripts": [
            "audit_nondeterminism.py",
            "verify_dst.py",
        ],
        "references": [
            "principles.md",
            "protocol.md",
            "feedback.md",
            "rust.md",
            "go.md",
            "ts.md",
            "python.md",
            "cpp.md",
            "jvm.md",
            "zig.md",
        ],
    },
    "dst-verify": {
        "scripts": [
            "verify_dst.py",
            "mine_bugfixes.py",
        ],
        "references": ["principles.md", "protocol.md", "feedback.md"],
    },
    "dst-triage": {
        "scripts": [
            "triage_seed.py",
            "audit_nondeterminism.py",
        ],
        "references": ["principles.md", "protocol.md"],
    },
    "dst-fix": {
        "scripts": [
            "triage_seed.py",
            "audit_nondeterminism.py",
            "verify_dst.py",
        ],
        "references": ["principles.md", "protocol.md"],
    },
    "dst-feedback": {
        "scripts": [
            "verify_dst.py",
            "triage_seed.py",
        ],
        "references": ["principles.md", "protocol.md", "feedback.md"],
    },
}


def sync_skills(root: Path) -> int:
    skills_root = root / "skills"
    copied = 0
    for skill, spec in SKILL_MANIFEST.items():
        skill_dir = skills_root / skill
        if not skill_dir.is_dir():
            print(f"Error: skill directory missing: {skill_dir}", file=sys.stderr)
            return 2
        for subdir in ("scripts", "references"):
            dest_dir = skill_dir / subdir
            if dest_dir.is_symlink():
                dest_dir.unlink()
            dest_dir.mkdir(parents=True, exist_ok=True)
            expected = set(spec.get(subdir, []))

            # Remove stale files or stray symlinks inside destination subdir
            for existing in list(dest_dir.iterdir()):
                if existing.is_symlink() or existing.name not in expected:
                    if existing.is_dir() and not existing.is_symlink():
                        shutil.rmtree(existing)
                    else:
                        existing.unlink()

            for fname in sorted(expected):
                src = root / subdir / fname
                if not src.is_file():
                    print(f"Error: canonical source file missing: {src}", file=sys.stderr)
                    return 2
                dst = dest_dir / fname
                if dst.is_symlink():
                    dst.unlink()
                shutil.copy2(src, dst)
                copied += 1

    print(f"Synced {copied} self-contained files across {len(SKILL_MANIFEST)} skills (0 symlinks).")
    return 0


def check_skills(root: Path) -> int:
    skills_root = root / "skills"
    errors: list[str] = []

    # 1. Fail on any symlink anywhere under skills/
    for dirpath, dirnames, filenames in os.walk(skills_root):
        dp = Path(dirpath)
        for name in [*dirnames, *filenames]:
            p = dp / name
            if p.is_symlink():
                errors.append(f"symlink forbidden under skills/: {p.relative_to(root)}")

    # 2. Verify every skill subdir has exact manifest files, byte-identical to root source
    actual_skills = {p.name for p in skills_root.iterdir() if p.is_dir()}
    if actual_skills != set(SKILL_MANIFEST):
        errors.append(
            f"skills directory set mismatch: actual={sorted(actual_skills)} manifest={sorted(SKILL_MANIFEST)}"
        )

    for skill, spec in SKILL_MANIFEST.items():
        skill_dir = skills_root / skill
        for subdir in ("scripts", "references"):
            dest_dir = skill_dir / subdir
            expected = set(spec.get(subdir, []))
            if dest_dir.is_symlink() or not dest_dir.is_dir():
                errors.append(f"missing real directory: {dest_dir.relative_to(root)}")
                continue
            actual = {p.name for p in dest_dir.iterdir() if not p.name.startswith(".")}
            if actual != expected:
                errors.append(
                    f"{dest_dir.relative_to(root)}: file set drift (actual={sorted(actual)}, expected={sorted(expected)})"
                )
            for fname in sorted(expected):
                src = root / subdir / fname
                dst = dest_dir / fname
                if not src.is_file():
                    errors.append(f"missing source file: {src.relative_to(root)}")
                    continue
                if not dst.is_file() or dst.is_symlink():
                    errors.append(f"missing real copied file: {dst.relative_to(root)}")
                    continue
                if dst.read_bytes() != src.read_bytes():
                    errors.append(
                        f"out of sync: {dst.relative_to(root)} differs from {src.relative_to(root)} (run python3 tools/sync_skills.py)"
                    )
                if subdir == "scripts":
                    src_exec = bool(src.stat().st_mode & stat.S_IXUSR)
                    dst_exec = bool(dst.stat().st_mode & stat.S_IXUSR)
                    if src_exec != dst_exec:
                        errors.append(f"executable bit mismatch: {dst.relative_to(root)}")

    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(f"OK: all {len(SKILL_MANIFEST)} skills are self-contained, symlink-free, and in sync.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT, help="DST repository root")
    parser.add_argument("--check", action="store_true", help="Verify sync and symlink-free state without modifying files")
    args = parser.parse_args()
    root = args.repo.resolve()
    return check_skills(root) if args.check else sync_skills(root)


if __name__ == "__main__":
    raise SystemExit(main())
