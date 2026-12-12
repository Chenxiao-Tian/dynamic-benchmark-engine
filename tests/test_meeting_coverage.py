"""Focused checks for literal expectations, masking, and retained failures."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_meeting_coverage as coverage
from totem_bench.core import read_json
from totem_bench.phase1 import sha256_file
from totem_bench.scenarios import ScenarioSpec


class MeetingCoverageTests(unittest.TestCase):
    def test_counts_masking_rejections_and_exact_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "coverage"
            result = coverage.run(out)
            self.assertTrue(result["passed"])
            self.assertEqual(result["single_module_configurations"], 3)
            self.assertEqual(result["multi_module_configurations"], 12)
            self.assertEqual(result["reference_checks_planned"], 15)
            self.assertEqual(result["graded_reference_checks"], 15)
            self.assertEqual(result["expected_rejections_passed"], 4)
            self.assertEqual(result["campaign_attempts_created"], 0)
            self.assertEqual(result["new_independent_task_count"], 0)
            self.assertEqual(result["human_reviewed_cases"], 0)
            self.assertEqual(result["review_candidate_cases_executed"], 0)
            self.assertEqual(result["masked_configuration_ids"], ["D15", "M02", "M07"])
            self.assertEqual(result["authored_literal_cases"], 14)
            self.assertEqual(result["authored_literal_checks"], 162)
            self.assertEqual(result["authored_literal_failures"], 0)
            extra = next(row for row in result["reference_checks"] if row["case_id"] == "X01")
            self.assertIsNone(extra["author_expectations_passed"])
            self.assertEqual(extra["author_expectation_checks"], [])
            for row in result["reference_checks"]:
                public = read_json(out / "cases" / row["case_id"] / "public.json")
                self.assertFalse({"gold", "environment", "recipe", "manifest"} & set(public))
                self.assertEqual(row["human_review_status"], "pending")
                self.assertEqual(read_json(out / "cases" / row["case_id"] / "grade.json")["passed"], row["grade_passed"])
            manifest = read_json(out / "HASH_MANIFEST.json")["files"]
            actual = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file() and p.name != "HASH_MANIFEST.json"}
            self.assertEqual(set(manifest), actual)
            self.assertTrue(all(sha256_file(out / path) == sha for path, sha in manifest.items()))
            with self.assertRaises(ValueError):
                coverage.run(out)

    def test_literal_mismatch_and_grader_exception_do_not_lose_cases_or_execution(self):
        cases = deepcopy(coverage.selected_cases())
        cases[0]["expected"]["gold.context.date"] = "2099-01-01"
        original_grade = ScenarioSpec.grade

        def grade(spec, instance, context, execution):
            if instance["recipe"]["id"] == "phase1.d03":
                raise RuntimeError("deliberate grader failure")
            return original_grade(spec, instance, context, execution)

        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "coverage"
            with patch.object(coverage, "selected_cases", return_value=cases), patch.object(ScenarioSpec, "grade", grade):
                result = coverage.run(out)
            self.assertFalse(result["passed"])
            self.assertEqual(result["reference_checks_planned"], 15)
            self.assertEqual(result["reference_executions_returned"], 15)
            self.assertEqual(result["graded_reference_checks"], 14)
            self.assertEqual(result["expected_rejections_passed"], 4)
            rows = {row["case_id"]: row for row in result["reference_checks"]}
            self.assertTrue(rows["D02"]["grade_passed"])
            self.assertFalse(rows["D02"]["author_expectations_passed"])
            self.assertFalse(rows["D02"]["check_passed"])
            self.assertEqual(rows["D03"]["status"], "grade_error")
            self.assertIsNone(rows["D03"]["grade_passed"])
            self.assertEqual(read_json(out / "cases/D03/execution.json")["outcome"], "completed")
            self.assertFalse((out / "cases/D03/grade.json").exists())
            self.assertTrue((out / "HASH_MANIFEST.json").is_file())


if __name__ == "__main__":
    unittest.main()
