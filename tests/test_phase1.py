import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from totem_bench import phase1
from totem_bench.core import read_json, write_json
from totem_bench.phase1_cases import definitions


class PhaseOneEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name) / "bundle"

    def build(self):
        return phase1.build_bundle(self.out)

    def test_reserved_review_material_is_never_executed(self):
        from totem_bench.cli import evaluate_instance
        with patch.object(phase1, "evaluate_instance", wraps=evaluate_instance) as called:
            summary = self.build()
        self.assertEqual(called.call_count, 36)
        self.assertEqual(summary["review_candidate_cases"], 12)
        for args, kwargs in called.call_args_list:
            self.assertFalse(args[0]["recipe"]["id"].startswith("phase1.r"))
        self.assertEqual(summary["human_reviewed_cases"], 0)
        self.assertEqual(summary["real_totem_runs"], 0)
        self.assertTrue(summary["gate_status"]["G1"].startswith("blocked"))

    def test_public_world_groups_do_not_cross_review_partition(self):
        summary = self.build()
        self.assertEqual(summary["cross_split_public_overlap"], 0)
        self.assertEqual(summary["unique_public_inputs_development"], 25)
        self.assertEqual(summary["unique_public_inputs_review"], 12)
        for directory in [self.out / "instances/public", self.out / "review_candidates/instances/public"]:
            for path in directory.glob("*.json"):
                world = read_json(path)
                self.assertEqual(path.stem, world["task_id"])
                self.assertTrue(path.stem.startswith("TASK-"))
                self.assertFalse({"gold", "environment", "recipe", "manifest", "instance_id"} & set(world))

    def test_frozen_inputs_are_reproducible_across_fresh_outputs(self):
        self.build()
        second = Path(self.temp.name) / "again"
        phase1.build_bundle(second)
        for folder in ("instances", "review_candidates/instances"):
            for path in (self.out / folder).rglob("*.json"):
                self.assertEqual(path.read_bytes(), (second / path.relative_to(self.out)).read_bytes())
        self.assertTrue(phase1.verify_bundle(self.out)["passed"])
        with self.assertRaises(ValueError):
            self.build()

    def test_all_bundle_bytes_are_reproducible_across_python_hash_seeds(self):
        checkout = Path(__file__).resolve().parents[1]
        outputs = []
        for seed in (7, 19):
            target = Path(self.temp.name) / ("process-" + str(seed))
            proc = subprocess.run([sys.executable, "-m", "totem_bench.phase1", "build", "--out", str(target)],
                                  cwd=checkout, env={**os.environ, "PYTHONHASHSEED": str(seed)},
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            outputs.append({str(p.relative_to(target)): p.read_bytes() for p in target.rglob("*") if p.is_file()})
        self.assertEqual(outputs[0].keys(), outputs[1].keys())
        for path in outputs[0]:
            self.assertEqual(outputs[0][path], outputs[1][path], path)

    def test_integrity_detects_tampering_and_untracked_addition(self):
        self.build()
        path = self.out / "summary.json"
        path.write_text("{}", encoding="utf-8")
        (self.out / "unexpected.txt").write_text("extra", encoding="utf-8")
        result = phase1.verify_bundle(self.out)
        self.assertFalse(result["passed"])
        self.assertIn("summary.json", result["failures"])
        self.assertIn("unexpected.txt", result["failures"])

    def test_integrity_rejects_path_escape(self):
        self.build()
        data = read_json(self.out / "INTEGRITY.json")
        data["files"][0]["path"] = "../outside"
        write_json(self.out / "INTEGRITY.json", data)
        with self.assertRaises(ValueError):
            phase1.verify_bundle(self.out)

    def test_expected_values_are_not_silently_replaced_by_gold(self):
        cases = definitions()
        cases[0]["expected"]["gold.selected_time"] = "19:30"
        with patch.object(phase1, "definitions", return_value=cases):
            with self.assertRaisesRegex(AssertionError, "authored contract"):
                self.build()

    def test_policy_suites_and_counterfactuals_are_kept_separate(self):
        self.build()
        schedules = read_json(self.out / "suites/rescheduling.json")
        expense = read_json(self.out / "suites/expense.json")
        self.assertEqual(len(schedules["instance_ids"]), 26)
        self.assertEqual(len(expense["instance_ids"]), 10)
        self.assertNotEqual(schedules["evaluation"], expense["evaluation"])
        checks = read_json(self.out / "metamorphic_checks.json")
        self.assertEqual(len(checks), 12)
        self.assertTrue(all(c["passed"] for c in checks))

    def test_coverage_reports_denominator_and_uncovered_pairs(self):
        self.build()
        coverage = read_json(self.out / "coverage.json")
        res = coverage["rescheduling"]
        self.assertEqual(res["valid_pair_denominator"], 44)
        self.assertLess(res["covered_pairs_in_frozen_development_suite"], res["valid_pair_denominator"])
        self.assertEqual(coverage["expense"]["valid_pair_denominator"], 28)
        self.assertTrue(all(res["component_coverage"].values()))


if __name__ == "__main__":
    unittest.main()
