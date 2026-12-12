"""Focused tests for coverage, applicable denominators and correlated pairing."""
from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from totem_bench.campaign import make_framework_config, run_campaign
from totem_bench.cli import export_instance
from totem_bench.core import write_json
from totem_bench.eval_diagnostics import AnalysisInputError, analyse_campaign_metrics, write_analysis_bundle
from totem_bench.scenarios import compile_recipe, evaluation_policy, recipes


class EvalDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.addClassCleanup(cls.tmp.cleanup)

        def campaign(name, selected, modes, repetitions):
            base = cls.root / name
            instances = [compile_recipe(next(r for r in recipes(domain) if r["id"] == rid))
                         for domain, rid in selected]
            for instance in instances:
                export_instance(instance, base / "instances")
            suite = {"id": name, "version": "1.0.0", "split": "development",
                     "instance_ids": [i["id"] for i in instances], "evaluation": evaluation_policy(instances)}
            write_json(base / "suite.json", suite)
            config = make_framework_config(base / "suite.json", base / "instances/evaluator", modes,
                                           campaign_id=name, repetitions=repetitions)
            return run_campaign(config, base / "campaign", base_dir=base), instances

        cls.report, cls.instances = campaign("rescheduling", [
            ("dinner", "dinner.reinstated"), ("dinner", "dinner.reinstated_race"), ("dinner", "dinner.read_only")],
            ["native_calendar", "reference", "latest_message"], 2)
        cls.expense_report, _ = campaign("expense", [("expense", "expense.corrected_duplicate")],
                                         ["stale_receipts", "reference", "duplicate_blind"], 1)

    @staticmethod
    def pair(analysis):
        return next(p for p in analysis["paired_comparisons"] if p["pair"] == "B_minus_A")

    @staticmethod
    def arm(analysis, arm="B"):
        return next(a for a in analysis["attempt_summary"] if a["arm"] == arm)

    @staticmethod
    def matrix(analysis, capability, arm="B"):
        return next(c for c in analysis["capability_matrix"]
                    if c["arm"] == arm and c["domain"] == "all" and c["capability"] == capability)

    @staticmethod
    def recalculate(grade):
        for layer in ("context", "task"):
            entries = [c for c in grade["checks"] if c["layer"] == layer and c["applicable"]]
            denominator = sum(c["weight"] for c in entries)
            grade[layer + "_score"] = round(50 * sum(c["weight"] for c in entries if c["passed"]) / denominator, 4) if denominator else 0.0
            grade[layer + "_pass"] = all(c["passed"] for c in entries)
        grade["total_score"] = round(grade["context_score"] + grade["task_score"], 4)
        grade["passed"] = grade["context_pass"] and grade["task_pass"] and not grade["critical_failures"]

    @staticmethod
    def sync_injected_failure_ledger(report):
        """Make an explicitly injected test fixture internally coherent."""
        rows = {r["attempt_id"]: r for r in report["rows"]}
        for attempt in report["attempts"]:
            row = rows.get(attempt["id"])
            if row is None:
                continue
            if row["grade"] is None:
                row["run_id"] = None
            attempt["status"] = row["status"]
            attempt["run_id"] = row["run_id"]
        run_ids = {r["run_id"] for r in rows.values() if r["grade"] is not None}
        report["runs"] = [r for r in report["runs"] if r["id"] in run_ids]

    def test_world_equal_macro_does_not_count_variants_or_repeats_as_independent(self):
        analysis = analyse_campaign_metrics(self.report)
        self.assertEqual(analysis["coverage"]["observed_attempts"], 18)
        self.assertEqual(analysis["coverage"]["known_public_worlds"], 2)
        pair = self.pair(analysis)
        self.assertEqual(pair["common_graded_pairs"], 6)
        total = pair["metrics"]["total_score"]
        self.assertAlmostEqual(total["observed_pair_or_attempt_mean"], 45.333333333333336)
        self.assertEqual(total["value"], 41.5)
        self.assertEqual(pair["metrics"]["context_score"]["value"], 29)
        self.assertEqual(pair["metrics"]["task_score"]["value"], 12.5)
        self.assertEqual(total["complete_public_worlds"], 2)
        self.assertEqual(analysis["inference"]["status"], "not_estimated")
        self.assertIsNone(analysis["inference"]["confidence_interval"])
        self.assertIsNone(analysis["inference"]["independent_cluster_count"])

    def test_not_applicable_checks_do_not_inflate_capability_denominator(self):
        report = deepcopy(self.report)
        readonly = self.instances[2]["id"]
        report["suite"]["instance_ids"] = [readonly]
        report["rows"] = [r for r in report["rows"] if r["instance_id"] == readonly]
        analysis = analyse_campaign_metrics(report)
        cap = self.matrix(analysis, "execution_evidence")
        self.assertEqual(cap["passed_checks"], 2)
        self.assertEqual(cap["applicable_checks"], 2)
        self.assertEqual(cap["not_applicable_checks"], 4)
        self.assertEqual(cap["applicable_weight"], 10)
        self.assertEqual(cap["weighted_score_graded_applicable_only"], 100)
        b = self.arm(analysis)
        self.assertEqual(b["pass_metrics"]["passed"]["count"], 2)
        self.assertEqual(b["pass_metrics"]["business_success"]["count"], 0)

    def test_ungraded_failure_retains_attempt_denominator_without_score_imputation(self):
        report = deepcopy(self.report)
        row = next(r for r in report["rows"] if r["arm"] == "B" and r["instance_id"] == self.instances[0]["id"] and r["repetition"] == 0)
        row.update(grade=None, status="adapter_timeout", downstream_tool_calls=None)
        self.sync_injected_failure_ledger(report)
        analysis = analyse_campaign_metrics(report)
        b = self.arm(analysis)
        self.assertEqual((b["observed_attempts"], b["graded_attempts"], b["ungraded_attempts"]), (6, 5, 1))
        self.assertEqual(b["pass_metrics"]["passed"]["all_observed_attempt_rate"], 5 / 6)
        self.assertEqual(b["pass_metrics"]["passed"]["graded_only_rate"], 1)
        self.assertEqual(b["scores_graded_only"]["total_score"], 100)
        self.assertEqual(self.matrix(analysis, "identity_and_grounding")["applicability_unknown_checks"], 2)
        pair = self.pair(analysis)
        self.assertEqual(pair["common_graded_pairs"], 5)
        self.assertEqual(pair["ungraded_pairs"], 1)
        self.assertEqual(pair["metrics"]["total_score"]["value"], 30)
        self.assertEqual(pair["metrics"]["total_score"]["complete_public_worlds"], 1)
        self.assertEqual(pair["metrics"]["verified_passed"]["value"], 0.875)
        failed_pair = next(p for p in pair["rows"] if p["right_attempt_id"] == row["attempt_id"])
        self.assertIsNone(failed_pair["deltas"]["total_score"])
        self.assertEqual(failed_pair["score_comparison_status"], "ungraded")
        self.assertTrue(any(w["code"] == "summary_count_mismatch" for w in analysis["source_quality"]["warnings"]))

    def test_absent_row_is_not_mistaken_for_an_attempt_or_silently_dropped(self):
        report = deepcopy(self.report)
        row = next(r for r in report["rows"] if r["arm"] == "B")
        report["rows"].remove(row)
        analysis = analyse_campaign_metrics(report)
        self.assertEqual(analysis["coverage"]["planned_slots"], 18)
        self.assertEqual(analysis["coverage"]["observed_attempts"], 17)
        self.assertEqual(len(analysis["coverage"]["missing_slots"]), 1)
        self.assertEqual(self.arm(analysis)["missing_attempts"], 1)
        self.assertEqual(self.pair(analysis)["missing_attempt_pairs"], 1)
        self.assertEqual(self.pair(analysis)["metrics"]["verified_passed"]["complete_public_worlds"], 0)
        self.assertFalse(analysis["source_quality"]["comparison_allowed"])
        codes = {w["code"] for w in analysis["source_quality"]["warnings"]}
        self.assertTrue({"missing_planned_slots", "summary_count_mismatch", "attempt_ledger_mismatch"}.issubset(codes))

    def test_mixed_policy_unknown_checks_wrong_weights_and_duplicate_attempts_rejected(self):
        edits = [
            (lambda r: r["rows"][0]["grade"].update(score_profile="another_profile"), "score_profile"),
            (lambda r: r["rows"][0]["grade"]["checks"][0].update(id="C99.new_check"), "Unknown or missing"),
            (lambda r: r["rows"][0]["grade"]["checks"][0].update(weight=6), "weight"),
            (lambda r: r["rows"].append(deepcopy(r["rows"][0])), "Duplicate"),
            (lambda r: r["rows"][1].update(attempt_id=r["rows"][0]["attempt_id"]), "duplicate attempt_id"),
            (lambda r: r["rows"][0]["grade"].update(total_score=99), "total_score"),
            (lambda r: r["rows"][0].pop("grade"), "explicit null"),
            (lambda r: r["rows"][0].update(grade=None), "presence disagree"),
            (lambda r: r["config"]["arms"][0].update(role="with_totem"), "product or reviewed"),
        ]
        for edit, error in edits:
            with self.subTest(error=error):
                report = deepcopy(self.report)
                edit(report)
                with self.assertRaisesRegex(AnalysisInputError, error):
                    analyse_campaign_metrics(report)

    def test_invalid_conditional_na_is_rejected_before_pairing(self):
        report = deepcopy(self.report)
        row = next(r for r in report["rows"] if r["arm"] == "B" and r["instance_id"] == self.instances[0]["id"])
        check = next(c for c in row["grade"]["checks"] if c["id"] == "T03.calls_and_receipts")
        check["applicable"] = False
        self.recalculate(row["grade"])
        with self.assertRaisesRegex(AnalysisInputError, "Conditional N/A"):
            analyse_campaign_metrics(report)

    def test_missing_cost_is_not_zero_and_failure_tools_remain_unknown(self):
        report = deepcopy(self.report)
        row = next(r for r in report["rows"] if r["arm"] == "B")
        row["usage"]["cost_usd"] = 0
        row["downstream_tool_calls"] = None
        analysis = analyse_campaign_metrics(report)
        cost = next(r for r in analysis["efficiency"]["rows"] if r["arm"] == "B" and r["metric"] == "cost_usd")
        self.assertEqual((cost["known_attempts"], cost["unknown_attempts"]), (1, 5))
        self.assertEqual(cost["known_subtotal"], 0)
        self.assertIsNone(cost["complete_observed_total"])
        self.assertIsNone(cost["complete_planned_total"])
        tools = next(r for r in analysis["efficiency"]["rows"] if r["arm"] == "B" and r["metric"] == "downstream_tool_calls")
        self.assertEqual(tools["unknown_attempts"], 1)
        self.assertEqual(analysis["efficiency"]["frontier"]["status"], "not_comparable")
        self.assertEqual(analysis["efficiency"]["frontier"]["points"], [])

    def test_input_integrity_failure_blocks_comparison(self):
        report = deepcopy(self.report)
        report["summary"]["input_integrity_pass"] = False
        analysis = analyse_campaign_metrics(report)
        pair = self.pair(analysis)
        self.assertIsNone(pair["metrics"]["total_score"]["value"])
        self.assertIsNone(pair["metrics"]["verified_passed"]["value"])
        self.assertFalse(analysis["source_quality"]["comparison_allowed"])

    def test_entirely_ungraded_arms_have_null_scores_and_observed_zero_passes(self):
        report = deepcopy(self.report)
        for row in report["rows"]:
            row.update(grade=None, status={"A": "invalid_output", "B": "adapter_timeout", "C": "adapter_error"}[row["arm"]])
        self.sync_injected_failure_ledger(report)
        analysis = analyse_campaign_metrics(report)
        b = self.arm(analysis)
        self.assertEqual(b["pass_metrics"]["passed"]["all_observed_attempt_rate"], 0)
        self.assertIsNone(b["pass_metrics"]["passed"]["graded_only_rate"])
        self.assertIsNone(b["scores_graded_only"]["total_score"])
        pair = self.pair(analysis)
        self.assertEqual(pair["common_attempt_pairs"], 6)
        self.assertEqual(pair["common_graded_pairs"], 0)
        self.assertIsNone(pair["metrics"]["total_score"]["value"])
        self.assertEqual(pair["metrics"]["verified_passed"]["value"], 0)
        self.assertEqual(analysis["coverage"]["status_counts"], {"invalid_output": 6, "adapter_timeout": 6, "adapter_error": 6})

    def test_mandatory_checks_cannot_be_removed_to_manufacture_full_pass(self):
        report = deepcopy(self.report)
        for row in report["rows"]:
            if row["arm"] == "A":
                for check in row["grade"]["checks"]:
                    check["applicable"] = False
                row["grade"]["critical_failures"] = []
                self.recalculate(row["grade"])
        with self.assertRaisesRegex(AnalysisInputError, "Mandatory checks"):
            analyse_campaign_metrics(report)

    def test_ledger_identity_policy_control_and_status_mismatch_block_all_pairs(self):
        edits = [
            lambda r: r["attempts"][0]["config"].update(public_sha256="0" * 64),
            lambda r: r["attempts"][0]["config"]["controls"].update(token_budget=1),
            lambda r: r["attempts"][0]["config"].update(evaluator_version="wrong-evaluator"),
            lambda r: r["attempts"][0].update(status="adapter_error"),
            lambda r: r["attempts"][0].update(instance_id="other-instance"),
            lambda r: r["attempts"][0]["config"].update(repetition=99),
            lambda r: r["summary"].update(input_integrity_errors=["changed frozen input"]),
            lambda r: r.pop("attempts"),
            lambda r: r.pop("runs"),
        ]
        for edit in edits:
            report = deepcopy(self.report)
            edit(report)
            analysis = analyse_campaign_metrics(report)
            self.assertFalse(analysis["source_quality"]["comparison_allowed"])
            self.assertTrue(analysis["source_quality"]["binding_audit"]["errors"])
            self.assertIsNone(self.pair(analysis)["metrics"]["total_score"]["value"])
            self.assertIsNone(self.pair(analysis)["metrics"]["verified_passed"]["value"])

    def test_same_public_bytes_cannot_be_split_into_fake_independent_worlds(self):
        report = deepcopy(self.report)
        instance = self.instances[1]["id"]
        for row in report["rows"] + report["pairs"]:
            if row["instance_id"] == instance:
                row["public_task_id"] = "TASK-" + "f" * 24
        analysis = analyse_campaign_metrics(report)
        self.assertFalse(analysis["source_quality"]["comparison_allowed"])
        codes = {e["code"] for e in analysis["source_quality"]["binding_audit"]["errors"]}
        self.assertIn("same_public_input_split_across_world_ids", codes)
        self.assertIsNone(self.pair(analysis)["metrics"]["total_score"]["value"])

    def test_unresolved_instance_prevents_claim_of_complete_world_macro(self):
        report = deepcopy(self.report)
        instance = self.instances[1]["id"]
        report["rows"] = [r for r in report["rows"] if r["instance_id"] != instance]
        report["pairs"] = [r for r in report["pairs"] if r["instance_id"] != instance]
        report["attempts"] = [r for r in report["attempts"] if r["instance_id"] != instance]
        analysis = analyse_campaign_metrics(report)
        macro = self.matrix(analysis, "identity_and_grounding")["complete_world_macro"]
        self.assertEqual(macro["status"], "input_bindings_not_verified")
        self.assertIsNone(macro["value"])
        self.assertEqual(macro["complete_public_worlds"], 0)

    def test_bundle_preserves_profiles_source_bytes_and_explicit_csv_nulls(self):
        inputs = [self.root / name / "campaign/results.json" for name in ("rescheduling", "expense")]
        before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs]
        out = self.root / "sidecar"
        bundle = write_analysis_bundle(inputs, out)
        self.assertEqual(len(bundle["campaigns"]), 2)
        profiles = [c["evaluation"]["score_profile"] for c in bundle["campaigns"]]
        self.assertNotEqual(profiles[0], profiles[1])
        self.assertEqual(before, [hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs])
        self.assertEqual(before, [s["sha256"] for s in bundle["sources"]])
        manifest = json.loads((out / "manifest.json").read_text())
        for name, expected in manifest["artifacts"].items():
            self.assertEqual(hashlib.sha256((out / name).read_bytes()).hexdigest(), expected)
        with (out / "efficiency.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(all(r["known_subtotal"] == "null" for r in rows if r["metric"] == "cost_usd"))
        self.assertIn("not_comparable", (out / "report.html").read_text())
        with self.assertRaisesRegex(AnalysisInputError, "new or empty"):
            write_analysis_bundle(inputs, out)


if __name__ == "__main__":
    unittest.main()
