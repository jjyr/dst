#!/usr/bin/env python3
"""Unit tests for the four DST skill-pack scripts."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def run_script(name: str, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        cwd=str(cwd or ROOT),
        capture_output=True,
        text=True,
    )


class AuditNondeterminismTest(unittest.TestCase):
    def test_scans_polyglot_leaks_skips_cfg_test_and_detects_dual_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
            (repo / "go.mod").write_text("module example.com/demo\n", encoding="utf-8")
            (repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
            (repo / "pyproject.toml").write_text('[project]\nname="demo"\n', encoding="utf-8")

            src = repo / "src"
            src.mkdir()
            (src / "sync.rs").write_text(
                "fn run() {\n"
                "    let now = SystemTime::now();\n"
                "    let id = Uuid::new_v4();\n"
                "    let _ = Command::new(\"git\");\n"
                "    tx.commit();\n"
                "}\n"
                "#[cfg(test)]\n"
                "mod tests {\n"
                "    fn ok() { let _ = Utc::now(); }\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "worker.go").write_text(
                "package worker\nfunc f() { _ = time.Now(); _ = exec.Command(\"sh\") }\n",
                encoding="utf-8",
            )
            (src / "client.ts").write_text(
                "export const f = () => Date.now() + Math.random();\n",
                encoding="utf-8",
            )
            (src / "job.py").write_text(
                "import time, uuid\ndef run():\n    return time.time(), uuid.uuid4()\n",
                encoding="utf-8",
            )
            # Test file must be ignored by default
            (src / "worker_test.go").write_text("package worker\nfunc t() { _ = time.Now() }\n", encoding="utf-8")

            res = run_script("audit_nondeterminism.py", "--repo", str(repo), "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(data["languages"], ["go", "python", "rust", "ts"])
            self.assertEqual(data["files_scanned"], 4)
            rule_ids = {
                item["rule_id"]
                for items in data["findings_by_category"].values()
                for item in items
            }
            self.assertIn("rust.system_time", rule_ids)
            self.assertIn("rust.uuid_v4", rule_ids)
            self.assertIn("rust.process_command", rule_ids)
            self.assertNotIn("rust.chrono_now", rule_ids)  # stripped inside #[cfg(test)]
            self.assertIn("go.time_now", rule_ids)
            self.assertIn("ts.date_now", rule_ids)
            self.assertIn("py.time_now", rule_ids)
            self.assertEqual(data["total_dual_write_candidates"], 1)

            # Strict gate fails when leak category is non-zero
            strict = run_script(
                "audit_nondeterminism.py",
                "--repo",
                str(repo),
                "--strict-categories",
                "wall_clock",
            )
            self.assertEqual(strict.returncode, 1)


class MineBugfixesTest(unittest.TestCase):
    def test_filters_non_code_commits_and_strips_non_code_diff_hunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def g(*args: str):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")

            # Commit 1: docs-only fix -> must be dropped
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            g("add", "README.md")
            g("commit", "-m", "fix(docs): typo in readme")

            # Commit 2: test-only fix -> must be dropped
            (repo / "tests").mkdir()
            (repo / "tests" / "test_foo.py").write_text("assert True\n", encoding="utf-8")
            g("add", "tests/test_foo.py")
            g("commit", "-m", "fix(tests): flaky assertion")

            # Commit 3: mixed fix (prod .rs + docs .md) -> kept, only .rs diff shown
            (repo / "src").mkdir()
            (repo / "src" / "sync.rs").write_text("fn sync() { /* v1 */ }\n", encoding="utf-8")
            g("add", "src/sync.rs")
            g("commit", "-m", "feat: initial sync")

            (repo / "src" / "sync.rs").write_text("fn sync() { /* enforce monotonic cursor */ }\n", encoding="utf-8")
            (repo / "README.md").write_text("updated doc noise\n", encoding="utf-8")
            g("add", "src/sync.rs", "README.md")
            g("commit", "-m", "fix(sync): enforce monotonic cursor on out-of-order refresh")

            # Add a second prod-code bugfix + extra docs-only fixes to verify --limit targets filtered count
            (repo / "src" / "sync.rs").write_text("fn sync() { /* retry sqlite busy */ }\n", encoding="utf-8")
            g("add", "src/sync.rs")
            g("commit", "-m", "fix(sync): retry transient sqlite busy error")
            (repo / "README.md").write_text("doc fix 2\n", encoding="utf-8")
            g("add", "README.md")
            g("commit", "-m", "fix(docs): another doc typo")

            res = run_script("mine_bugfixes.py", "--repo", str(repo), "--limit", "2", "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(data["dropped_non_code_only"], 1)  # skipped newest doc-only fix and stopped once 2 prod fixes found
            self.assertEqual(data["returned"], 2)
            by_sha = {c["subject"]: c for c in data["commits"]}
            commit = by_sha["fix(sync): enforce monotonic cursor on out-of-order refresh"]
            self.assertEqual(commit["prod_files"], ["src/sync.rs"])
            self.assertEqual(commit["dropped_files_count"], 1)
            self.assertIn("ordering_consistency", commit["signals"])
            self.assertIn("monotonic cursor", commit["diff_preview"])
            self.assertNotIn("updated doc noise", commit["diff_preview"])

            full = json.loads(run_script("mine_bugfixes.py", "--repo", str(repo), "--limit", "10", "--format", "json").stdout)
            self.assertEqual(full["dropped_non_code_only"], 3)
            self.assertEqual(full["returned"], 2)


class VerifyDstTest(unittest.TestCase):
    def test_imports_determinism_telemetry_and_sabotage_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def g(*args: str):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")

            (repo / "crates" / "engine").mkdir(parents=True)
            (repo / "crates" / "engine" / "Cargo.toml").write_text('[package]\nname = "demo-engine"\n', encoding="utf-8")
            (repo / "crates" / "engine" / "lib.rs").write_text("pub const OK: bool = true;\n", encoding="utf-8")

            (repo / "crates" / "sim").mkdir(parents=True)
            (repo / "crates" / "sim" / "main.rs").write_text("use demo_engine::OK;\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "init")

            # 0. state-paths keeps both persistent and temporary storage outside target repo
            st = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths")
            self.assertEqual(st.returncode, 0, st.stderr)
            st_data = json.loads(st.stdout)
            self.assertFalse(st_data["persistent_dir"].startswith(str(repo.resolve())))
            self.assertFalse(st_data["temporary_dir"].startswith(str(repo.resolve())))

            # 1. imports check passes
            imp = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "imports", "--sim-dir", "crates/sim")
            self.assertEqual(imp.returncode, 0, imp.stderr)
            self.assertEqual(json.loads(imp.stdout)["verdict"], "PASS")

            # 2. determinism double-run check
            det = run_script(
                "verify_dst.py",
                "--repo",
                str(repo),
                "--format",
                "json",
                "determinism",
                "--run-cmd",
                f'{sys.executable} -c "import json; open(\'{{report}}\',\'w\').write(json.dumps({{\'digest\':\'abc\',\'elapsed_ms\':12}}))"',
            )
            self.assertEqual(det.returncode, 0, det.stderr)
            self.assertEqual(json.loads(det.stdout)["verdict"], "PASS_DETERMINISTIC")

            # 3. telemetry check rejects vacuous fault
            rep = repo / "report.json"
            rep.write_text(json.dumps({"faults": [{"name": "disk_busy", "armed": 2, "fired": 0}]}), encoding="utf-8")
            tel = run_script("verify_dst.py", "--format", "json", "telemetry", "--report-json", str(rep))
            self.assertEqual(tel.returncode, 1)
            self.assertEqual(len(json.loads(tel.stdout)["vacuous_faults"]), 1)
            rep.unlink()

            # 4. sabotage probe expects failure and unconditionally reverts prod file
            orig = (repo / "crates" / "engine" / "lib.rs").read_text(encoding="utf-8")
            (repo / "crates" / "engine" / "lib.rs").write_text("pub const OK: bool = false;\n", encoding="utf-8")
            sab = run_script(
                "verify_dst.py",
                "--repo",
                str(repo),
                "--format",
                "json",
                "sabotage",
                "--sim-dir",
                "crates/sim",
                "--run-cmd",
                f"{sys.executable} -c \"import sys; sys.exit(0 if 'true' in open('crates/engine/lib.rs').read() else 1)\"",
            )
            self.assertEqual(sab.returncode, 0, sab.stderr)
            self.assertEqual(json.loads(sab.stdout)["verdict"], "PASS_BUG_CAUGHT")
            self.assertEqual((repo / "crates" / "engine" / "lib.rs").read_text(encoding="utf-8"), orig)


class TriageSeedTest(unittest.TestCase):
    def test_repro_classification_and_corpus_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Deterministic failure -> packet saved outside repo in $TMPDIR
            rep = run_script(
                "triage_seed.py",
                "--repo",
                str(repo),
                "--format",
                "json",
                "repro",
                "--run-cmd",
                f'{sys.executable} -c "import sys; print(\'ASSERTION FAILED: rev 3 -> 2\', file=sys.stderr); sys.exit(1)"',
                "--repeats",
                "3",
            )
            self.assertEqual(rep.returncode, 0, rep.stderr)
            data = json.loads(rep.stdout)
            self.assertEqual(data["classification"], "DETERMINISTIC_FAILURE")
            packet = Path(data["packet_path"])
            self.assertTrue(packet.is_file())
            self.assertFalse(str(packet).startswith(str(repo.resolve())))
            packet.unlink()

            # Corpus recording deduplicates cleanly
            corpus = repo / "regressions.txt"
            r1 = run_script("triage_seed.py", "record", "--corpus", str(corpus), "--scenario", "chaos", "--seed", "42", "--ops", "60", "--note", "Bug #1")
            r2 = run_script("triage_seed.py", "record", "--corpus", str(corpus), "--scenario", "chaos", "--seed", "42", "--ops", "60", "--note", "Bug #1")
            self.assertEqual(r1.returncode, 0)
            self.assertEqual(r2.returncode, 0)
            self.assertEqual(len(corpus.read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
