#!/usr/bin/env python3
"""Unit tests for the four DST skill-pack scripts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def run_script(
    name: str,
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *args],
        cwd=str(cwd or ROOT),
        env=merged_env,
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

    def test_preserves_multiple_dual_writes_in_same_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
            src = repo / "src"
            src.mkdir()
            (src / "ops.rs").write_text(
                "fn create() {\n"
                "    create_pr();\n"
                "    tx.commit();\n"
                "}\n"
                "\n"
                "fn push() {\n"
                "    git_push();\n"
                "    save_state();\n"
                "}\n",
                encoding="utf-8",
            )
            res = run_script("audit_nondeterminism.py", "--repo", str(repo), "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(data["total_dual_write_candidates"], 2)
            ext_lines = {dw["external_line"] for dw in data["dual_write_candidates"]}
            self.assertEqual(ext_lines, {2, 7})

    def test_extended_languages_and_comment_string_masking(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src").mkdir()
            (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
            (repo / "Sources" / "Core").mkdir(parents=True)
            (repo / "lib").mkdir()

            # C++ with real leaks + masked block comment and string literal
            (repo / "src" / "store.cpp").write_text(
                "void run() {\n"
                "    auto t = std::chrono::system_clock::now();\n"
                "    std::unordered_map<int, int> m;\n"
                '    const char* msg = "std::random_device";\n'
                "    /* gettimeofday(nullptr, nullptr); */\n"
                "}\n",
                encoding="utf-8",
            )
            # Java + dual-write with SQL string literal + excluded Java test file
            (repo / "src" / "main" / "java" / "com" / "acme" / "Svc.java").write_text(
                "package com.acme;\n"
                "class Svc {\n"
                "    void f() {\n"
                "        long t = System.currentTimeMillis();\n"
                "        String id = UUID.randomUUID().toString();\n"
                "        HttpClient.newHttpClient();\n"
                '        db.run("INSERT INTO jobs VALUES (1)");\n'
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            (repo / "src" / "main" / "java" / "com" / "acme" / "SvcTest.java").write_text(
                "class SvcTest { void t() { Thread.sleep(1); } }\n", encoding="utf-8"
            )
            # Kotlin + excluded test
            (repo / "src" / "Sync.kt").write_text(
                "fun sync() { val t = Clock.System.now(); GlobalScope.launch {} }\n", encoding="utf-8"
            )
            (repo / "src" / "SyncTest.kt").write_text(
                "fun t() { Thread.sleep(1) }\n", encoding="utf-8"
            )
            # Scala + excluded spec
            (repo / "src" / "Job.scala").write_text(
                "object Job { val x = scala.util.Random.nextInt(); val ec = ExecutionContext.Implicits.global }\n",
                encoding="utf-8",
            )
            (repo / "src" / "JobSpec.scala").write_text(
                "object JobSpec { Thread.sleep(1) }\n", encoding="utf-8"
            )
            # C# + excluded test
            (repo / "src" / "Worker.cs").write_text(
                "class Worker { void Run() { var t = DateTime.UtcNow; var g = Guid.NewGuid(); } }\n",
                encoding="utf-8",
            )
            (repo / "src" / "WorkerTests.cs").write_text(
                "class WorkerTests { void T() { Thread.Sleep(1); } }\n", encoding="utf-8"
            )
            # Zig with inline test block that MUST be stripped
            (repo / "src" / "replica.zig").write_text(
                "pub fn step() void {\n"
                "    _ = std.time.milliTimestamp();\n"
                "    _ = std.crypto.random;\n"
                "}\n"
                'test "inline zig test" {\n'
                "    std.Thread.sleep(10);\n"
                "}\n",
                encoding="utf-8",
            )
            # Swift + excluded test
            (repo / "Sources" / "Core" / "Sync.swift").write_text(
                "func run() { _ = Date.now; _ = URLSession.shared }\n", encoding="utf-8"
            )
            (repo / "Sources" / "Core" / "SyncTests.swift").write_text(
                "func t() { _ = Process() }\n", encoding="utf-8"
            )
            # Ruby + excluded spec
            (repo / "lib" / "worker.rb").write_text(
                "def run\n  t = Time.now\n  id = SecureRandom.hex\n  # sleep(5)\nend\n", encoding="utf-8"
            )
            (repo / "lib" / "worker_spec.rb").write_text("sleep(1)\n", encoding="utf-8")
            # Elixir + excluded test
            (repo / "lib" / "node.ex").write_text(
                "defmodule Node do\n  def f, do: {System.system_time(), :crypto.strong_rand_bytes(8)}\nend\n",
                encoding="utf-8",
            )
            (repo / "lib" / "node_test.exs").write_text("Process.sleep(1)\n", encoding="utf-8")
            # PHP + excluded test
            (repo / "src" / "Client.php").write_text(
                "<?php\n$t = microtime(true);\n$b = random_bytes(16);\n", encoding="utf-8"
            )
            (repo / "src" / "ClientTest.php").write_text("<?php sleep(1);\n", encoding="utf-8")

            res = run_script("audit_nondeterminism.py", "--repo", str(repo), "--format", "json")
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(
                data["languages"],
                ["cpp", "csharp", "elixir", "java", "kotlin", "php", "ruby", "scala", "swift", "zig"],
            )
            self.assertEqual(data["files_scanned"], 10)
            rule_ids = {
                item["rule_id"]
                for items in data["findings_by_category"].values()
                for item in items
            }
            for expected in (
                "cpp.chrono_now",
                "cpp.unordered_container",
                "java.system_time",
                "java.unseeded_rng",
                "kotlin.system_time",
                "kotlin.thread_spawn",
                "scala.unseeded_rng",
                "scala.thread_spawn",
                "csharp.datetime_now",
                "csharp.unseeded_rng",
                "zig.std_time",
                "zig.os_rng",
                "swift.date_now",
                "swift.raw_net",
                "ruby.time_now",
                "ruby.rng",
                "elixir.time_now",
                "elixir.rng",
                "php.time_now",
                "php.rng",
            ):
                self.assertIn(expected, rule_ids)

            # Masked comments/strings, excluded test files, and Zig inline test blocks must NOT trigger
            for forbidden in (
                "cpp.os_rng",
                "cpp.c_time",
                "java.thread_sleep",
                "kotlin.thread_sleep",
                "scala.thread_sleep",
                "csharp.sleep",
                "zig.thread_sleep",
                "swift.process_exec",
                "ruby.sleep",
                "elixir.sleep",
                "php.sleep",
            ):
                self.assertNotIn(forbidden, rule_ids)

            # SQL string inside Svc.java still triggers dual-write candidate
            self.assertEqual(data["total_dual_write_candidates"], 1)
            self.assertEqual(data["dual_write_candidates"][0]["file"], "src/main/java/com/acme/Svc.java")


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

            # 3. telemetry check enforces canonical v2 dst.report schema and rejects vacuous faults
            rep = repo / "report.json"
            rep.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "kind": "dst.report",
                        "seed": 1,
                        "faults": {"disk_busy": {"armed": 2, "fired": 0}},
                        "oracles": {"monotonic": 5},
                        "never": {"blocked_command": 0},
                    }
                ),
                encoding="utf-8",
            )
            tel = run_script("verify_dst.py", "telemetry", "--report-json", str(rep), "--format", "json")
            self.assertEqual(tel.returncode, 1)
            tel_data = json.loads(tel.stdout)
            self.assertEqual(tel_data["schema_version"], 2)
            self.assertEqual(tel_data["kind"], "dst.gate.telemetry")
            self.assertFalse(tel_data["ok"])
            self.assertEqual(len(tel_data["vacuous_faults"]), 1)
            self.assertEqual(len(tel_data["never_gate_violations"]), 0)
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

    def test_state_paths_default_uses_tempdir_not_home_local(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as custom_state:
            repo = Path(tmp)
            env_default = {
                "DST_STATE_DIR": "",
                "XDG_STATE_HOME": str(Path.home() / ".local" / "state"),
            }
            st = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths",
                env=env_default,
            )
            self.assertEqual(st.returncode, 0, st.stderr)
            data = json.loads(st.stdout)
            expected_default_root = str(Path(tempfile.gettempdir()) / "dst-state")
            self.assertTrue(
                data["persistent_dir"].startswith(expected_default_root),
                f"expected default persistent_dir under {expected_default_root}, got {data['persistent_dir']}",
            )
            self.assertNotIn(".local", Path(data["persistent_dir"]).parts)

            st_custom = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths",
                env={"DST_STATE_DIR": custom_state},
            )
            self.assertEqual(st_custom.returncode, 0, st_custom.stderr)
            custom_data = json.loads(st_custom.stdout)
            self.assertTrue(
                custom_data["persistent_dir"].startswith(str(Path(custom_state) / "dst")),
                custom_data["persistent_dir"],
            )

    def test_state_paths_staleness_detection(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as state_dir:
            repo = Path(tmp)
            def g(*args: str) -> str:
                return subprocess.run(
                    ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
                ).stdout.strip()

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")
            (repo / "src").mkdir()
            target = repo / "src" / "core.rs"
            target.write_text("pub fn v() -> u32 { 1 }\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "v1")
            rev1 = g("rev-parse", "HEAD")

            env = {"DST_STATE_DIR": state_dir}
            st1 = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "state-paths", "--mkdir", "--format", "json", env=env).stdout
            )
            self.assertEqual(st1["schema_version"], 2)
            self.assertEqual(st1["kind"], "dst.state_paths")
            pdir = Path(st1["persistent_dir"])
            (pdir / "blueprint.md").write_text(f"# Blueprint\nRepository: {repo.name}\nRevision: {rev1}\n", encoding="utf-8")
            exc_add = run_script(
                "verify_dst.py", "--repo", str(repo), "exclusions",
                "--action", "add", "--id", "e1", "--file", "src/core.rs", "--reason", "pure helper",
                "--format", "json", env=env,
            )
            self.assertEqual(exc_add.returncode, 0, exc_add.stderr)
            self.assertEqual(json.loads(exc_add.stdout)["kind"], "dst.exclusions.add")

            exc_chk = run_script("verify_dst.py", "--repo", str(repo), "exclusions", "--action", "check", "--format", "json", env=env)
            self.assertEqual(exc_chk.returncode, 0, exc_chk.stderr)

            fresh = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths", env=env).stdout
            )
            self.assertEqual(fresh["staleness"]["blueprint"]["status"], "fresh")
            self.assertEqual(fresh["staleness"]["exclusions"]["status"], "fresh")

            # Advance repo -> both blueprint and exclusion must be flagged stale
            target.write_text("pub fn v() -> u32 { 2 }\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "v2")
            stale = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths", env=env).stdout
            )
            self.assertEqual(stale["staleness"]["blueprint"]["status"], "stale")
            self.assertEqual(stale["staleness"]["exclusions"]["status"], "stale")
            self.assertEqual(len(stale["staleness"]["exclusions"]["stale_entries"]), 1)
            self.assertEqual(
                run_script("verify_dst.py", "--repo", str(repo), "exclusions", "--action", "check", "--format", "json", env=env).returncode,
                1,
            )

    def test_preflight_dynamic_tiers_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def g(*args: str):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")

            for name in ("eng-a", "eng-b", "eng-c", "eng-d"):
                d = repo / "crates" / name
                d.mkdir(parents=True)
                (d / "Cargo.toml").write_text(f'[package]\nname = "{name}"\n', encoding="utf-8")
                (d / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")

            sim = repo / "crates" / "sim"
            sim.mkdir(parents=True)
            (sim / "main.rs").write_text("use eng_a::f;\nfn main() { f(); }\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "init")

            # Tier S (1 file, small)
            pre_s = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "preflight", "--sim-dir", "crates/sim")
            self.assertEqual(pre_s.returncode, 0, pre_s.stderr)
            d_s = json.loads(pre_s.stdout)
            self.assertEqual(d_s["recommended_plan"]["tier"], "S")
            self.assertEqual(len(d_s["recommended_plan"]["workers"]), 1)
            self.assertEqual(d_s["recommended_plan"]["workers"][0]["dimensions"], ["wiring", "faults", "oracle"])

            # Fail closed when subagents are unavailable
            no_sub = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "preflight",
                "--sim-dir", "crates/sim", "--subagents-available", "false",
            )
            self.assertEqual(no_sub.returncode, 1)
            no_sub_data = json.loads(no_sub.stdout)
            self.assertEqual(no_sub_data["kind"], "dst.gate.preflight")
            self.assertFalse(no_sub_data["ok"])
            self.assertEqual(no_sub_data["verdict"], "BLOCKED")

            # Fail closed on failing baseline --run-cmd
            bad_base = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "preflight",
                "--sim-dir", "crates/sim", "--run-cmd", f"{sys.executable} -c \"import sys; sys.exit(1)\"",
            )
            self.assertEqual(bad_base.returncode, 1)
            self.assertEqual(json.loads(bad_base.stdout)["verdict"], "BLOCKED")

            # Tier M (medium size, without vs with fault seams)
            for i in range(8):
                (sim / f"s{i}.rs").write_text("use eng_a::f;\n" + ("let x = 1;\n" * 180), encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "tier m no faults")
            pre_m2 = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "preflight", "--sim-dir", "crates/sim").stdout
            )
            self.assertEqual(pre_m2["recommended_plan"]["tier"], "M")
            self.assertEqual(len(pre_m2["recommended_plan"]["workers"]), 2)

            (sim / "faults.rs").write_text("// failpoint injection\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "tier m with faults")
            pre_m3 = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "preflight", "--sim-dir", "crates/sim").stdout
            )
            self.assertEqual(pre_m3["recommended_plan"]["tier"], "M")
            self.assertEqual(len(pre_m3["recommended_plan"]["workers"]), 3)

            # Tier L (4 prod crates referenced) + bounded usable slots
            (sim / "all.rs").write_text("use eng_a::f; use eng_b::f; use eng_c::f; use eng_d::f;\n", encoding="utf-8")
            # Also leave an extra dirty file to test dirty check blocking without --use-worktree
            g("add", "crates/sim/all.rs")
            g("commit", "-m", "tier l")
            pre_l = json.loads(
                run_script(
                    "verify_dst.py", "--repo", str(repo), "--format", "json", "preflight",
                    "--sim-dir", "crates/sim", "--usable-slots", "3",
                ).stdout
            )
            self.assertEqual(pre_l["recommended_plan"]["tier"], "L")
            self.assertEqual(len(pre_l["recommended_plan"]["workers"]), 5)  # 4 shards + 1 global oracle
            self.assertEqual(pre_l["recommended_plan"]["max_concurrent_workers"], 3)

            (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
            dirty_block = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "preflight", "--sim-dir", "crates/sim")
            self.assertEqual(dirty_block.returncode, 1)
            dirty_wt = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "preflight",
                "--sim-dir", "crates/sim", "--use-worktree",
            )
            self.assertEqual(dirty_wt.returncode, 0, dirty_wt.stderr)

    def test_sabotage_worktree_build_gate_and_expect_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            def g(*args: str):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")
            (repo / "crates" / "engine").mkdir(parents=True)
            lib_rs = repo / "crates" / "engine" / "lib.rs"
            lib_rs.write_text("pub const OK: bool = true;\n", encoding="utf-8")
            (repo / "README.md").write_text("orig\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "init")

            # Create an unrelated local uncommitted edit that MUST survive untouched
            (repo / "README.md").write_text("local user edit\n", encoding="utf-8")

            patch = repo.parent / "sabotage.patch"
            patch.write_text(
                "--- a/crates/engine/lib.rs\n"
                "+++ b/crates/engine/lib.rs\n"
                "@@ -1 +1 @@\n"
                "-pub const OK: bool = true;\n"
                "+pub const OK: bool = false;\n",
                encoding="utf-8",
            )

            # 1. Build failure must return ERROR_SABOTAGE_DID_NOT_COMPILE (exit 2), NEVER PASS_BUG_CAUGHT
            bad_build = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "sabotage",
                "--worktree", "--patch-file", str(patch),
                "--build-cmd", f"{sys.executable} -c \"import sys; sys.exit(1)\"",
                "--run-cmd", f"{sys.executable} -c \"import sys; sys.exit(1)\"",
            )
            self.assertEqual(bad_build.returncode, 2)
            self.assertEqual(json.loads(bad_build.stdout)["verdict"], "ERROR_SABOTAGE_DID_NOT_COMPILE")
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "local user edit\n")

            # 2. Unexpected panic fails --expect-pattern check
            wrong_err = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "sabotage",
                "--worktree", "--patch-file", str(patch),
                "--build-cmd", f"{sys.executable} -c \"import sys; sys.exit(0)\"",
                "--run-cmd", f"{sys.executable} -c \"import sys; print('random panic', file=sys.stderr); sys.exit(1)\"",
                "--expect-pattern", "ORACLE_MONOTONIC_VIOLATION",
            )
            self.assertEqual(wrong_err.returncode, 1)
            self.assertEqual(json.loads(wrong_err.stdout)["verdict"], "FAIL_UNEXPECTED_FAILURE_MODE")

            # 3. Clean compile + matching Oracle failure passes without touching main worktree
            ok_sab = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "sabotage",
                "--worktree", "--patch-file", str(patch),
                "--build-cmd", f"{sys.executable} -c \"import sys; sys.exit(0)\"",
                "--run-cmd", f"{sys.executable} -c \"import sys; s=open('crates/engine/lib.rs').read(); print('ORACLE_MONOTONIC_VIOLATION' if 'false' in s else 'ok', file=sys.stderr); sys.exit(1 if 'false' in s else 0)\"",
                "--expect-pattern", "ORACLE_MONOTONIC_VIOLATION",
            )
            self.assertEqual(ok_sab.returncode, 0, ok_sab.stderr)
            ok_data = json.loads(ok_sab.stdout)
            self.assertEqual(ok_data["verdict"], "PASS_BUG_CAUGHT")
            self.assertTrue(ok_data["main_worktree_untouched"])
            self.assertEqual((repo / "README.md").read_text(encoding="utf-8"), "local user edit\n")
            self.assertEqual(lib_rs.read_text(encoding="utf-8"), "pub const OK: bool = true;\n")
            patch.unlink()

    def test_ledger_init_and_reconcile_contract(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ext:
            repo = Path(tmp)
            ext_dir = Path(ext)
            def g(*args: str):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            g("init")
            g("config", "user.email", "test@example.com")
            g("config", "user.name", "Test")
            (repo / "crates" / "engine").mkdir(parents=True)
            (repo / "crates" / "engine" / "lib.rs").write_text("line1\nline2\nline3\n", encoding="utf-8")
            (repo / "crates" / "sim").mkdir(parents=True)
            (repo / "crates" / "sim" / "main.rs").write_text("use engine;\n", encoding="utf-8")
            g("add", ".")
            g("commit", "-m", "init")

            # Seed coverage ledger from mock audit + bugfixes JSON
            audit_json = ext_dir / "audit.json"
            audit_json.write_text(
                json.dumps(
                    {
                        "dual_write_candidates": [
                            {"file": "crates/engine/lib.rs", "external_line": 1, "external_snippet": "push()", "commit_line": 2, "commit_snippet": "commit()"}
                        ],
                        "findings_by_category": {
                            "wall_clock": [{"file": "crates/engine/lib.rs", "line": 3, "rule_id": "rust.system_time", "snippet": "now()"}]
                        },
                    }
                ),
                encoding="utf-8",
            )
            bugfixes_json = ext_dir / "bugfixes.json"
            bugfixes_json.write_text(
                json.dumps(
                    {
                        "commits": [
                            {"sha": "a1b2c3d4", "score": 5, "subject": "fix(sync): monotonic cursor", "prod_files": ["crates/engine/lib.rs"], "signals": ["ordering_consistency"]},
                            {"sha": "e5f6a7b8", "score": 1, "subject": "fix: minor label", "prod_files": ["crates/engine/lib.rs"], "signals": []},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            ledger_path = ext_dir / "coverage_ledger.jsonl"
            init_res = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "ledger",
                "--action", "init", "--ledger", str(ledger_path),
                "--audit-json", str(audit_json), "--bugfixes-json", str(bugfixes_json),
            )
            self.assertEqual(init_res.returncode, 0, init_res.stderr)
            self.assertEqual(json.loads(init_res.stdout)["total_rows"], 3)

            # Open rows fail check
            chk_open = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "ledger", "--action", "check", "--ledger", str(ledger_path))
            self.assertEqual(chk_open.returncode, 1)

            # Prepare canonical v2 mechanical gate JSONs
            g_imp = ext_dir / "g_imp.json"
            g_det = ext_dir / "g_det.json"
            g_tel = ext_dir / "g_tel.json"
            g_sab = ext_dir / "g_sab.json"
            g_imp.write_text(json.dumps({"schema_version": 2, "kind": "dst.gate.imports", "ok": True, "verdict": "PASS", "prod_packages_referenced": {"engine": 2}}), encoding="utf-8")
            g_det.write_text(json.dumps({"schema_version": 2, "kind": "dst.gate.determinism", "ok": True, "verdict": "PASS_DETERMINISTIC", "run1_digest": "aaa", "run2_digest": "aaa"}), encoding="utf-8")
            g_tel.write_text(json.dumps({"schema_version": 2, "kind": "dst.gate.telemetry", "ok": True, "verdict": "PASS", "vacuous_faults": [], "never_gate_violations": []}), encoding="utf-8")
            g_sab.write_text(json.dumps({"schema_version": 2, "kind": "dst.gate.sabotage", "ok": True, "verdict": "PASS_BUG_CAUGHT", "mutated_files": ["crates/engine/lib.rs"]}), encoding="utf-8")

            # 1. Reconcile rejects hallucinated line number and missing sabotage_proposals
            bad_rev = ext_dir / "rev_bad.json"
            bad_rev.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "kind": "dst.reviewer",
                        "reviewer": "reviewer-all",
                        "pass": 1,
                        "dimensions_covered": ["wiring", "faults", "oracle"],
                        "verdict": "PASS",
                        "proof_type": "read-only",
                        "commands_run": [],
                        "reviewed_files": ["crates/engine/lib.rs"],
                        "findings": [
                            {"severity": "advisory", "title": "note", "location": "crates/engine/lib.rs:999", "evidence": "bad line"}
                        ],
                        "sabotage_proposals": [],
                        "resolved_questions": [],
                    }
                ),
                encoding="utf-8",
            )
            rec_bad = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "reconcile",
                "--reviewer-json", str(bad_rev),
                "--gate-json", str(g_imp), "--gate-json", str(g_det), "--gate-json", str(g_tel), "--gate-json", str(g_sab),
            )
            self.assertEqual(rec_bad.returncode, 1)
            bad_errs = json.loads(rec_bad.stdout)["contract_errors"]
            self.assertTrue(any("out of bounds" in e for e in bad_errs))
            self.assertTrue(any("sabotage_proposals" in e for e in bad_errs))

            # Close all 3 ledger rows and verify re-init preserves closed rows
            rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertTrue(any(r["kind"] == "seam" and r.get("category") == "wall_clock" for r in rows))
            rows[0].update({"status": "covered", "coverage_ref": "crates/sim/main.rs:1"})
            rows[1].update({"status": "not_applicable", "reason": "outside simulated core"})
            rows[2].update({"status": "deferred", "reason": "tracked in follow-up wave"})
            ledger_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

            reinit = json.loads(
                run_script(
                    "verify_dst.py", "--repo", str(repo), "--format", "json", "ledger",
                    "--action", "init", "--ledger", str(ledger_path),
                    "--audit-json", str(audit_json), "--bugfixes-json", str(bugfixes_json),
                ).stdout
            )
            self.assertEqual(reinit["added_rows"], 0)
            self.assertEqual(reinit["preserved_rows"], 3)
            self.assertEqual(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "ledger", "--action", "check", "--ledger", str(ledger_path)).returncode,
                0,
            )

            # 2. Reconcile approves valid 2-pass saturated run and writes deterministic markdown report
            rev_p1 = ext_dir / "rev_p1.json"
            rev_p2 = ext_dir / "rev_p2.json"
            base_rev = {
                "schema_version": 2,
                "kind": "dst.reviewer",
                "reviewer": "reviewer-all",
                "dimensions_covered": ["wiring", "faults", "oracle"],
                "verdict": "PASS",
                "proof_type": "read-only",
                "commands_run": [],
                "reviewed_files": ["crates/engine/lib.rs", "crates/sim/main.rs"],
                "findings": [
                    {
                        "severity": "advisory",
                        "title": "minor note",
                        "location": "crates/engine/lib.rs:2",
                        "evidence": "checked",
                        "change_conditions": "none",
                    }
                ],
                "sabotage_proposals": [
                    {"dimension": "wiring", "target": "crates/engine/lib.rs:1", "mutation": "flip guard"}
                ],
                "resolved_questions": [],
            }
            rev_p1.write_text(json.dumps({**base_rev, "pass": 1}), encoding="utf-8")
            rev_p2.write_text(json.dumps({**base_rev, "reviewer": "reviewer-all-p2", "pass": 2}), encoding="utf-8")
            out_md = ext_dir / "verify-report.md"

            rec_ok = run_script(
                "verify_dst.py", "--repo", str(repo), "--format", "json", "reconcile",
                "--reviewer-json", str(rev_p1), "--reviewer-json", str(rev_p2),
                "--gate-json", str(g_imp), "--gate-json", str(g_det), "--gate-json", str(g_tel), "--gate-json", str(g_sab),
                "--ledger", str(ledger_path),
                "--out-md", str(out_md),
            )
            self.assertEqual(rec_ok.returncode, 0, rec_ok.stdout + rec_ok.stderr)
            rec_data = json.loads(rec_ok.stdout)
            self.assertEqual(rec_data["schema_version"], 2)
            self.assertEqual(rec_data["kind"], "dst.reconcile")
            self.assertTrue(rec_data["ok"])
            self.assertEqual(rec_data["verdict"], "APPROVED")
            self.assertEqual(rec_data["saturation_status"], "saturated")
            self.assertEqual(len(rec_data["advisory_findings"]), 1)  # deduplicated across pass 1 & pass 2
            self.assertEqual(rec_data["advisory_findings"][0]["change_conditions"], "none")
            self.assertTrue(out_md.is_file())
            self.assertIn("APPROVED", out_md.read_text(encoding="utf-8"))

    def test_imports_discovery_for_extended_languages(self):
        cases = [
            (
                "java",
                {"src/main/java/com/acme/engine/Store.java": "package com.acme.engine;\npublic class Store {}\n"},
                "sim",
                {"SimWorld.java": "import com.acme.engine.Store;\nclass SimWorld {}\n"},
            ),
            (
                "csharp",
                {"Engine/Acme.Engine.csproj": "<Project><PropertyGroup><RootNamespace>Acme.Engine</RootNamespace></PropertyGroup></Project>\n"},
                "Sim",
                {"World.cs": "using Acme.Engine;\nclass World {}\n"},
            ),
            (
                "zig",
                {"build.zig": "// zig\n", "src/replica.zig": "pub const ok = true;\n"},
                "sim",
                {"vopr.zig": 'const replica = @import("replica.zig");\n'},
            ),
            (
                "swift",
                {"Package.swift": "// swift-tools-version:5.9\n", "Sources/EngineCore/Node.swift": "public struct Node {}\n"},
                "Sim",
                {"World.swift": "import EngineCore\n"},
            ),
            (
                "cpp",
                {"CMakeLists.txt": "project(demo)\n", "include/wal.hpp": "struct Wal {};\n"},
                "sim",
                {"main.cpp": '#include "wal.hpp"\nint main() { return 0; }\n'},
            ),
        ]
        for label, prod_files, sim_rel, sim_files in cases:
            with self.subTest(lang=label), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                for rel, body in prod_files.items():
                    p = repo / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(body, encoding="utf-8")
                for rel, body in sim_files.items():
                    p = repo / sim_rel / rel
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(body, encoding="utf-8")
                res = run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "imports", "--sim-dir", sim_rel)
                self.assertEqual(res.returncode, 0, f"{label}: {res.stdout} {res.stderr}")
                self.assertEqual(json.loads(res.stdout)["verdict"], "PASS")


class TriageSeedTest(unittest.TestCase):
    def test_repro_classification_and_corpus_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Deterministic failure -> packet saved in unified dst-tmp-<slug>-<10hex> dir matching verify_dst.py
            st_temp = json.loads(
                run_script("verify_dst.py", "--repo", str(repo), "--format", "json", "state-paths").stdout
            )["temporary_dir"]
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
            self.assertEqual(data["schema_version"], 2)
            self.assertEqual(data["kind"], "dst.triage.repro")
            self.assertEqual(data["verdict"], "DETERMINISTIC_FAILURE")
            packet = Path(data["packet_path"])
            self.assertTrue(packet.is_file())
            self.assertEqual(str(packet.parent), st_temp)
            self.assertFalse(str(packet).startswith(str(repo.resolve())))
            packet.unlink()

            # Corpus recording deduplicates cleanly and supports --format json
            corpus = repo / "regressions.txt"
            r1 = run_script("triage_seed.py", "record", "--corpus", str(corpus), "--scenario", "chaos", "--seed", "42", "--ops", "60", "--note", "Bug #1", "--format", "json")
            r2 = run_script("triage_seed.py", "record", "--corpus", str(corpus), "--scenario", "chaos", "--seed", "42", "--ops", "60", "--note", "Bug #1", "--format", "json")
            self.assertEqual(r1.returncode, 0)
            self.assertEqual(r2.returncode, 0)
            self.assertEqual(json.loads(r1.stdout)["verdict"], "RECORDED")
            self.assertEqual(json.loads(r2.stdout)["verdict"], "ALREADY_RECORDED")
            self.assertEqual(len(corpus.read_text(encoding="utf-8").splitlines()), 1)

            # validate-verdict enforces canonical v2 dst.triage.verdict handoff contract
            (repo / "src").mkdir(exist_ok=True)
            (repo / "src" / "app.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
            verdict_path = Path(st_temp) / "triage-verdict-test.json"
            verdict_path.parent.mkdir(parents=True, exist_ok=True)
            verdict_path.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "kind": "dst.triage.verdict",
                        "verdict": "PROD_BUG",
                        "proof_type": "executed",
                        "repro": {"run_cmd": "pytest", "scenario": "chaos", "seed": 42, "packet_path": str(packet)},
                        "root_cause": {"location": "src/app.py:2", "violated_contract": "monotonic revision"},
                        "evidence": "3/3 repro",
                        "counterevidence": "checked fake fidelity",
                        "recommended_fix": {"boundary": "src/app.py", "siblings": []},
                    }
                ),
                encoding="utf-8",
            )
            val_ok = run_script("triage_seed.py", "--repo", str(repo), "validate-verdict", "--verdict-json", str(verdict_path), "--format", "json")
            self.assertEqual(val_ok.returncode, 0, val_ok.stdout + val_ok.stderr)
            self.assertEqual(json.loads(val_ok.stdout)["verdict"], "PASS")
            verdict_path.unlink()

    def test_extracts_snippets_for_extended_languages(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src").mkdir()
            (repo / "src" / "wal.cpp").write_text("int a = 1;\nassert(rev >= prev);\n", encoding="utf-8")
            (repo / "src" / "replica.zig").write_text("const x = 1;\nstd.debug.assert(ok);\n", encoding="utf-8")
            rep = run_script(
                "triage_seed.py",
                "--repo",
                str(repo),
                "--format",
                "json",
                "repro",
                "--run-cmd",
                f'{sys.executable} -c "import sys; print(\'FAIL at src/wal.cpp:2 and src/replica.zig:2\', file=sys.stderr); sys.exit(1)"',
                "--repeats",
                "2",
            )
            self.assertEqual(rep.returncode, 0, rep.stderr)
            packet = Path(json.loads(rep.stdout)["packet_path"])
            text = packet.read_text(encoding="utf-8")
            self.assertIn("src/wal.cpp:2", text)
            self.assertIn("src/replica.zig:2", text)
            packet.unlink()


class SkillPackagingTest(unittest.TestCase):
    def test_skills_have_no_symlinks_and_match_source(self):
        # 1. Mechanical sync check (zero symlinks + byte-identical copies)
        res = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "sync_skills.py"), "--check"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

        # 2. Every expected skill exists and every scripts/*.py and references/*.md referenced in each SKILL.md exists inside that skill dir
        expected_skills = {"dst", "dst-mine", "dst-build", "dst-verify", "dst-triage", "dst-fix", "dst-feedback"}
        actual_skills = {p.parent.name for p in (ROOT / "skills").glob("*/SKILL.md")}
        self.assertEqual(actual_skills, expected_skills)

        ref_re = re.compile(r"\b((?:scripts|references)/[A-Za-z0-9_.-]+\.(?:py|md))\b")
        for skill_md in sorted((ROOT / "skills").glob("*/SKILL.md")):
            skill_dir = skill_md.parent
            text = skill_md.read_text(encoding="utf-8")
            for rel_ref in sorted(set(ref_re.findall(text))):
                target = skill_dir / rel_ref
                self.assertTrue(
                    target.is_file() and not target.is_symlink(),
                    f"{skill_md.relative_to(ROOT)} references missing/symlinked {rel_ref}",
                )


if __name__ == "__main__":
    unittest.main()
