import json
import tempfile
import unittest
from pathlib import Path

from test_scripts import ROOT, run_script


class FeedbackAndSwarmTelemetryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.ledger = self.tmp / "coverage_ledger.jsonl"

    def write_json(self, name, data):
        path = self.tmp / name
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return str(path)

    def verify(self, *args):
        return run_script("verify_dst.py", "--repo", str(ROOT), "--format", "json", *args)

    def ledger_cmd(self, action, *args):
        return self.verify("ledger", "--action", action, "--ledger", str(self.ledger), *args)

    def test_feedback_ledger_lifecycle_and_reconcile(self):
        finding = self.write_json("finding.json", {
            "findings": [{
                "source_kind": "review",
                "source_ref": "ext-review-pr-42-comment-7",
                "summary": "Crash after external write before local commit causes duplicate side effect on retry",
                "boundary": "src/billing/charge.py:80",
                "invariant": "at_most_once",
                "gap_types": ["failpoint", "oracle"],
            }],
        })
        init = self.ledger_cmd("init", "--feedback-json", finding)
        self.assertEqual(init.returncode, 0, init.stderr)
        init_data = json.loads(init.stdout)
        self.assertEqual(init_data["added_rows"], 1)
        row_id, = init_data["feedback_row_ids"]
        self.assertTrue(row_id.startswith("fb-"))
        self.assertEqual(self.ledger_cmd("check").returncode, 1)

        # Missing required coverage_ref fails
        bad_close = self.ledger_cmd("close", "--row-id", row_id, "--status", "covered")
        self.assertNotEqual(bad_close.returncode, 0)

        # Proper close records gap_types, primitives, and coverage_ref
        closed = self.ledger_cmd(
            "close",
            "--row-id", row_id,
            "--status", "covered",
            "--coverage-ref", "corpus/regressions.txt#42 + swarm:billing_chaos",
            "--gap-type", "swarm_weight",
            "--primitive", "fault:crash_after_external_write",
            "--primitive", "oracle:at_most_once",
        )
        self.assertEqual(closed.returncode, 0, closed.stderr)
        closed_out = json.loads(closed.stdout)
        self.assertEqual(closed_out["schema_version"], 2)
        self.assertEqual(closed_out["kind"], "dst.ledger.close")
        closed_row = closed_out["row"]
        self.assertEqual(closed_row["status"], "covered")
        self.assertEqual(closed_row["gap_types"], ["failpoint", "oracle", "swarm_weight"])
        self.assertIn("fault:crash_after_external_write", closed_row["primitives"])
        self.assertEqual(self.ledger_cmd("check").returncode, 0)

        # Re-importing preserves covered status
        reinit = self.ledger_cmd("init", "--feedback-json", finding)
        self.assertEqual(reinit.returncode, 0, reinit.stderr)
        self.assertEqual(json.loads(reinit.stdout)["added_rows"], 0)
        stored = json.loads(self.ledger.read_text(encoding="utf-8").strip())
        self.assertEqual(stored["status"], "covered")

        # Reconcile validates --feedback-row against ledger
        reviewer = self.write_json("reviewer.json", {
            "schema_version": 2,
            "kind": "dst.reviewer",
            "reviewer": "independent-reviewer",
            "pass": 1,
            "verdict": "PASS",
            "proof_type": "read-only",
            "commands_run": [],
            "dimensions_covered": ["wiring", "faults", "oracle"],
            "reviewed_files": ["scripts/verify_dst.py"],
            "findings": [],
            "sabotage_proposals": [
                {"dimension": "wiring", "target": "scripts/verify_dst.py:1", "mutation": "break guard"}
            ],
            "resolved_questions": [],
        })
        rec_ok = self.verify(
            "reconcile",
            "--reviewer-json", reviewer,
            "--required-gates", "",
            "--allow-dirty",
            "--ledger", str(self.ledger),
            "--feedback-row", row_id,
        )
        self.assertEqual(rec_ok.returncode, 0, rec_ok.stdout + rec_ok.stderr)

        rec_unknown = self.verify(
            "reconcile",
            "--reviewer-json", reviewer,
            "--required-gates", "",
            "--allow-dirty",
            "--ledger", str(self.ledger),
            "--feedback-row", "fb-doesnotexist",
        )
        self.assertEqual(rec_unknown.returncode, 1)
        self.assertIn("unknown feedback row", rec_unknown.stdout)

    def test_feedback_rejects_duplicate_entries_in_same_file(self):
        dup = self.write_json("dup.json", {
            "findings": [
                {"source_kind": "user_report", "source_ref": "issue-9", "summary": "first"},
                {"source_kind": "user_report", "source_ref": "issue-9", "summary": "duplicate"},
            ],
        })
        res = self.ledger_cmd("init", "--feedback-json", dup)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("duplicate feedback finding", res.stderr)

    def test_feedback_deferred_and_not_applicable_disposition(self):
        finding = self.write_json("na.json", {
            "findings": [{
                "source_kind": "incident",
                "source_ref": "inc-88",
                "summary": "Third-party OAuth page CSS overflow",
            }],
        })
        init = self.ledger_cmd("init", "--feedback-json", finding)
        row_id, = json.loads(init.stdout)["feedback_row_ids"]

        # Must provide --reason
        self.assertNotEqual(self.ledger_cmd("close", "--row-id", row_id, "--status", "not_applicable").returncode, 0)
        ok = self.ledger_cmd(
            "close", "--row-id", row_id, "--status", "not_applicable",
            "--reason", "Pure external UI layout bug outside stateful simulation boundary",
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(self.ledger_cmd("check").returncode, 0)

    def test_swarm_batch_telemetry_probabilistic_faults_and_co_occurrence(self):
        # 4 random seeds: crash_after_write is armed probabilistically and fires in 2 seeds,
        # co-occurring with clock_skew in seed 2 and storage_busy in seed 4.
        batch_report = self.write_json("swarm-batch.json", {
            "schema_version": 2,
            "kind": "dst.report",
            "seeds": [
                {
                    "seed": 1,
                    "faults": {
                        "crash_after_write": {"armed": 1, "fired": 0},
                        "clock_skew": {"armed": 1, "fired": 1},
                    },
                    "oracles": {"at_most_once": 10},
                    "never": {"blocked_command": 0},
                },
                {
                    "seed": 2,
                    "faults": {
                        "crash_after_write": {"armed": 1, "fired": 1},
                        "clock_skew": {"armed": 1, "fired": 1},
                    },
                    "oracles": {"at_most_once": 12},
                    "never": {"blocked_command": 0},
                },
                {
                    "seed": 3,
                    "faults": {
                        "crash_after_write": {"armed": 1, "fired": 0},
                        "storage_busy": {"armed": 1, "fired": 0},
                    },
                    "oracles": {"at_most_once": 8},
                    "never": {"blocked_command": 0},
                },
                {
                    "seed": 4,
                    "faults": {
                        "crash_after_write": {"armed": 1, "fired": 1},
                        "storage_busy": {"armed": 1, "fired": 2},
                    },
                    "oracles": {"at_most_once": 15},
                    "never": {"blocked_command": 0},
                },
            ],
        })
        res = self.verify(
            "telemetry",
            "--report-json", batch_report,
            "--require-fault", "crash_after_write",
            "--require-oracle", "at_most_once",
            "--min-co-occurring", "2",
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out["verdict"], "PASS")
        self.assertEqual(out["mode"], "batch")
        self.assertEqual(out["seed_count"], 4)
        self.assertEqual(out["vacuous_faults"], [])
        self.assertEqual(out["multi_fault_seeds"], 2)
        self.assertEqual(out["co_occurring_seeds_by_fault"]["crash_after_write"], 2)
        self.assertEqual(out["oracle_totals"]["at_most_once"], 45)

    def test_swarm_batch_telemetry_rejects_isolated_only_or_vacuous_or_never(self):
        # crash_after_write fires ONLY in isolation (never co-occurs with another fault)
        isolated_report = self.write_json("isolated.json", {
            "schema_version": 2,
            "kind": "dst.report",
            "seeds": [
                {
                    "seed": 1,
                    "faults": {"crash_after_write": {"armed": 1, "fired": 1}},
                    "oracles": {"at_most_once": 5},
                },
                {
                    "seed": 2,
                    "faults": {"clock_skew": {"armed": 1, "fired": 1}},
                    "oracles": {"at_most_once": 5},
                },
            ],
        })
        res_iso = self.verify(
            "telemetry",
            "--report-json", isolated_report,
            "--require-fault", "crash_after_write",
            "--min-co-occurring", "1",
        )
        self.assertEqual(res_iso.returncode, 1)
        out_iso = json.loads(res_iso.stdout)
        self.assertEqual(out_iso["verdict"], "FAIL")
        self.assertTrue(out_iso["co_occurrence_violations"])

        # Fault armed across batch but never fired -> vacuous
        vacuous_report = self.write_json("vacuous.json", {
            "schema_version": 2,
            "kind": "dst.report",
            "seeds": [
                {"seed": 1, "faults": {"dead_fp": {"armed": 2, "fired": 0}}},
                {"seed": 2, "faults": {"dead_fp": {"armed": 1, "fired": 0}}},
            ],
        })
        res_vac = self.verify("telemetry", "--report-json", vacuous_report)
        self.assertEqual(res_vac.returncode, 1)
        out_vac = json.loads(res_vac.stdout)
        self.assertEqual(len(out_vac["vacuous_faults"]), 1)
        self.assertEqual(out_vac["vacuous_faults"][0]["name"], "dead_fp")

        # never! hit in one seed fails the whole batch
        never_report = self.write_json("never.json", {
            "schema_version": 2,
            "kind": "dst.report",
            "seeds": [
                {"seed": 1, "faults": {"fp": {"armed": 1, "fired": 1}}, "never": {"blocked_command": 0}},
                {"seed": 2, "faults": {"fp": {"armed": 1, "fired": 1}}, "never": {"blocked_command": 1}},
            ],
        })
        res_nev = self.verify("telemetry", "--report-json", never_report)
        self.assertEqual(res_nev.returncode, 1)
        out_nev = json.loads(res_nev.stdout)
        self.assertEqual(len(out_nev["never_gate_violations"]), 1)


if __name__ == "__main__":
    unittest.main()
