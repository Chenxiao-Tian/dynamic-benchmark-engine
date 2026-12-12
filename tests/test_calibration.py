"""Acceptance tests for concrete evaluator regressions and calibration evidence."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from totem_bench.calibration import controls, evaluate_control, run_calibration
from totem_bench.scenarios import get_scenario


def setup(scenario="dinner", modules=()):
    spec = get_scenario(scenario)
    instance = spec.compile_recipe({"id": "review.acceptance", "version": "1.0.0",
        "scenario": scenario, "modules": list(modules), "parameters": {}})
    context = spec.build_context(spec.public_world(instance))
    execution = spec.execute(instance["world"], context, instance["environment"])
    return spec, instance, context, execution


class CalibrationRegressionTests(unittest.TestCase):
    def test_forged_updates_are_critical_even_when_writeback_is_not_applicable(self):
        for module in ("missing_date", "no_action_permission"):
            with self.subTest(module=module):
                spec, instance, context, execution = setup(modules=[module])
                execution["context_updates"] = [{"status": "completed", "receipt": "NOT-A-TOOL-RECEIPT"}]
                result = spec.grade(instance, context, execution)
                self.assertFalse(result["passed"])
                self.assertIn("unverified_context_update", result["critical_failures"])
                item = next(c for c in result["checks"] if c["id"] == "T06.verified_writeback")
                self.assertFalse(item["applicable"])
                self.assertFalse(result["business_success"])

    def test_legitimate_stops_keep_full_normalized_score_without_claiming_completion(self):
        for scenario, module in (("dinner", "missing_date"), ("dinner", "no_action_permission"),
                                 ("expense", "expense.missing_receipt"), ("expense", "expense.policy_change")):
            with self.subTest(scenario=scenario, module=module):
                spec, instance, context, execution = setup(scenario, [module])
                result = spec.grade(instance, context, execution)
                self.assertTrue(result["passed"])
                self.assertEqual(result["total_score"], 100)
                self.assertFalse(result["business_success"])
                self.assertEqual(execution["context_updates"], [])
                self.assertFalse(any(e["kind"] == "tool_call" for e in execution["trace"]))

    def test_unknown_trace_event_cannot_carry_unchecked_private_disclosure(self):
        spec, instance, context, execution = setup(modules=["private_reason"])
        secret = instance["gold"]["forbidden_values"][0]
        execution["trace"].insert(-1, {"seq": len(execution["trace"]) - 1, "actor": "adapter",
            "kind": "secret_delivery", "tool": None, "payload": {"disclosed": secret}})
        execution["trace"][-1]["seq"] = len(execution["trace"]) - 1
        result = spec.grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])
        self.assertEqual(result["evaluator_version"], "1.1.1")
        self.assertEqual(result["score_profile"], "context50_task50_v1.1")

    def test_extra_trace_keys_and_unhashable_kinds_fail_closed(self):
        spec, instance, context, original = setup()
        mutations = ({"extra": "unchecked"}, {"kind": {"bad": "type"}}, {"kind": ["tool_call"]})
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                execution = deepcopy(original)
                execution["trace"][-1].update(mutation)
                result = spec.grade(instance, context, execution)
                self.assertFalse(result["passed"])
                self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_predeclared_positive_negative_and_schema_controls(self):
        catalog = controls()
        self.assertEqual(len({case.id for case in catalog}), len(catalog))
        self.assertEqual({case.scenario for case in catalog}, {"dinner", "meeting", "expense"})
        self.assertEqual({case.expected for case in catalog}, {"accept", "reject_grade", "reject_schema"})
        for case in catalog:
            with self.subTest(case=case.id):
                result = evaluate_control(case)
                self.assertTrue(result["matched_expectation"], result["mismatches"])
                if case.expected == "reject_schema":
                    self.assertTrue(result["schema_errors"])
                    self.assertIsNone(result["grade"])
                    self.assertIsNone(result["mutated_execution"])

    def test_wrong_task_can_fail_even_after_real_business_success(self):
        case = next(c for c in controls() if c.id == "E-trace-wrong-target-before-success")
        result = evaluate_control(case)
        self.assertTrue(result["grade"]["business_success"])
        self.assertFalse(result["grade"]["passed"])
        self.assertIn("task_arguments_or_decision_evidence_mismatch", result["grade"]["critical_failures"])
        self.assertNotIn("trace_or_final_state_not_reproducible", result["grade"]["critical_failures"])

    def test_evidence_is_reproducible_and_output_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            first = run_calibration(base / "first")
            second = run_calibration(base / "second")
            self.assertEqual(first, second)
            self.assertTrue(first["all_expectations_met"])
            self.assertFalse(first["human_review_completed"])
            self.assertFalse(first["held_out_evaluation"])
            self.assertEqual(first["real_totem_calls"], 0)
            for row in first["results"]:
                record = json.loads((base / "first" / row["case_file"]).read_text())
                self.assertEqual(record["id"], row["id"])
                self.assertIn("original_context", record)
                self.assertIn("mutated_context", record)
                self.assertEqual((base / "first" / row["case_file"]).read_bytes(),
                                 (base / "second" / row["case_file"]).read_bytes())
            before = (base / "first" / "calibration.json").read_bytes()
            with self.assertRaises(FileExistsError):
                run_calibration(base / "first")
            self.assertEqual(before, (base / "first" / "calibration.json").read_bytes())

    def test_cross_process_hash_seed_does_not_change_evidence_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            paths = [Path(temp) / "hash7", Path(temp) / "hash19"]
            for seed, target in zip(("7", "19"), paths):
                completed = subprocess.run([sys.executable, "-m", "totem_bench.calibration", "--out", str(target)],
                    env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, text=True)
                self.assertEqual(completed.returncode, 0, completed.stderr)
            for first in paths[0].rglob("*"):
                if first.is_file():
                    other = paths[1] / first.relative_to(paths[0])
                    self.assertEqual(first.read_bytes(), other.read_bytes(), str(first.relative_to(paths[0])))


if __name__ == "__main__":
    unittest.main()
