"""Acceptance tests for honest paired denominators and frozen experiment inputs."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from totem_bench.campaign import (InputChangedError, make_framework_config, run_campaign)
from totem_bench.cli import export_instance
from totem_bench.core import write_json
from totem_bench.scenarios import compile_recipe, evaluation_policy, recipes, scenario_for_instance
from totem_bench.storage import Store


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.instances = [compile_recipe(next(r for r in recipes("dinner") if r["id"] == "dinner.baseline")),
                          compile_recipe(next(r for r in recipes("dinner") if r["id"] == "dinner.missing_date"))]
        self._suite(self.instances)
        self.config = make_framework_config(self.root / "suite.json", self.root / "instances/evaluator",
                                            ["native_calendar", "reference", "latest_message"])

    def _suite(self, instances):
        for instance in instances:
            export_instance(instance, self.root / "instances")
        self.suite = {"id": "test-paired", "version": "1.0.0", "split": "development",
                      "instance_ids": [i["id"] for i in instances], "evaluation": evaluation_policy(instances)}
        write_json(self.root / "suite.json", self.suite)

    def run_case(self, config=None, out="out"):
        return run_campaign(config or self.config, self.root / out, base_dir=self.root)

    def adapter(self, body):
        path = self.root / "candidate.py"
        path.write_text(body, encoding="utf-8")
        return {"kind": "adapter", "command": shlex.join([sys.executable, str(path)]), "protocol": "context_v1"}

    def test_complete_pairs_separate_correct_stops_and_business_success(self):
        self.config["repetitions"] = 2
        report = self.run_case()
        self.assertEqual(report["summary"]["attempts_total"], 12)
        self.assertEqual(report["summary"]["graded_runs"], 12)
        self.assertEqual(len(report["pairs"]), 4)
        self.assertTrue(all(p["complete_graded_triplet"] for p in report["pairs"]))
        reference = report["summary"]["arms"]["B"]
        self.assertEqual(reference["passed"]["all_attempt_rate"], 1.0)
        self.assertEqual(reference["business_success"]["all_attempt_rate"], 0.5)
        self.assertEqual(report["summary"]["real_totem_runs"], 0)
        self.assertFalse(report["summary"]["formal_gate2_pass"])
        self.assertEqual(reference["model_usage"]["input_tokens"]["unknown_attempts"], 4)
        self.assertIsNone(reference["model_usage"]["input_tokens"]["complete_total"])
        self.assertEqual(reference["statuses"], {"finished": 4})

    def test_null_output_failure_never_disappears_or_uses_reference(self):
        self.config["arms"][1]["source"] = self.adapter("print('null')\n")
        report = self.run_case()
        s = report["summary"]
        self.assertEqual(s["attempts_total"], 6)
        self.assertEqual(s["graded_runs"], 4)
        b = s["arms"]["B"]
        self.assertEqual(b["statuses"], {"invalid_output": 2})
        self.assertEqual(b["passed"]["all_attempt_rate"], 0)
        self.assertIsNone(b["passed"]["graded_only_rate"])
        self.assertIsNone(b["mean_scores_graded_only"]["total_score"])
        self.assertTrue(all(p["paired_score_deltas"]["B_minus_A"] is None for p in report["pairs"]))
        with Store(self.root / "out/benchmark.sqlite3") as store:
            self.assertEqual(len(store.list_attempts()), 6)
            self.assertEqual(len(store.list_runs()), 4)

    def test_adapter_attempt_is_durable_before_invocation_and_input_is_public(self):
        self.config["arms"][1]["source"] = {"kind": "adapter", "command": "dummy", "protocol": "context_v1"}
        observed = []

        def candidate(source, world, timeout, capture):
            with Store(self.root / "out/benchmark.sqlite3") as store:
                observed.append([a for a in store.list_attempts() if a["status"] == "started"])
            self.assertTrue(observed[-1])
            self.assertNotIn("gold", world)
            self.assertNotIn("environment", world)
            self.assertNotIn("recipe", world)
            spec = scenario_for_instance(self.instances[0])
            from totem_bench.campaign import _unknown_telemetry
            return spec.build_context(world), _unknown_telemetry()

        with patch("totem_bench.campaign._invoke", side_effect=candidate):
            report = self.run_case()
        self.assertEqual(len(observed), 2)
        self.assertEqual(report["summary"]["arms"]["B"]["passed"]["count"], 2)

    def test_failure_and_timeout_have_retained_artifact_and_time(self):
        for n, body, timeout, expected in [("crash", "import sys\nprint('intentional failure',file=sys.stderr)\nsys.exit(7)\n", 3, "adapter_error"),
                                           ("timeout", "import time\ntime.sleep(0.3)\n", 0.03, "adapter_timeout")]:
            with self.subTest(n=n):
                config = deepcopy(self.config)
                config["controls"]["adapter_timeout_seconds"] = timeout
                config["arms"][0]["source"] = self.adapter(body)
                report = self.run_case(config, n)
                selected = [r for r in report["rows"] if r["arm"] == "A"]
                self.assertTrue(all(r["status"] == expected for r in selected))
                self.assertTrue(all(r["timing"]["upstream_seconds"] > 0 for r in selected))
                self.assertTrue(all((self.root / n / r["artifact_directory"] / "stdio.json").exists() for r in selected))
                self.assertTrue(all(r["grade"] is None for r in selected))

    def test_file_context_reads_are_bound_to_public_id_even_for_counterfactuals(self):
        other = compile_recipe(next(r for r in recipes("dinner") if r["id"] == "dinner.availability_flip"))
        self._suite([self.instances[0], other])
        config = make_framework_config(self.root / "suite.json", self.root / "instances/evaluator",
                                       ["native_calendar", "reference", "latest_message"])
        self.assertEqual(self.instances[0]["world"]["task_id"], other["world"]["task_id"])
        contexts = self.root / "contexts"
        world = self.instances[0]["world"]
        write_json(contexts / (world["task_id"] + ".json"), scenario_for_instance(other).build_context(world))
        config["arms"][2]["source"] = {"kind": "context_files", "directory": str(contexts)}
        report = self.run_case(config)
        self.assertEqual(report["summary"]["arms"]["C"]["passed"]["count"], 2)
        self.assertEqual(len(report["pairs"]), 2)

    def test_missing_context_file_is_recorded_and_not_fabricated(self):
        self.config["arms"][2]["source"] = {"kind": "context_files", "directory": str(self.root / "missing")}
        report = self.run_case()
        self.assertEqual(report["summary"]["arms"]["C"]["statuses"], {"invalid_output": 2})

    def test_suite_change_is_refused_before_output(self):
        self.suite["version"] = "changed"
        write_json(self.root / "suite.json", self.suite)
        with self.assertRaises(InputChangedError):
            self.run_case()
        self.assertFalse((self.root / "out").exists())

    def test_frozen_suite_output_preserves_exact_minified_source_bytes(self):
        raw = json.dumps(self.suite, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        (self.root / "suite.json").write_bytes(raw)
        self.config["suite_sha256"] = hashlib.sha256(raw).hexdigest()
        report = self.run_case()
        self.assertTrue(report["summary"]["input_integrity_pass"])
        self.assertEqual((self.root / "out/suite.json").read_bytes(), raw)
        manifest = json.loads((self.root / "out/manifest.json").read_text())
        self.assertEqual(manifest["artifacts"]["suite.json"], self.config["suite_sha256"])

    def test_suite_change_between_validation_and_copy_is_rejected(self):
        from totem_bench import campaign
        original = campaign._load_inputs

        def changed(config, base):
            result = original(config, base)
            path = self.root / "suite.json"
            path.write_bytes(path.read_bytes() + b"\n")
            return result

        with patch.object(campaign, "_load_inputs", side_effect=changed), self.assertRaisesRegex(InputChangedError, "during input validation"):
            self.run_case()
        self.assertFalse((self.root / "out").exists())

    def test_instance_change_during_adapter_marks_integrity_failure(self):
        self.config["arms"][0]["source"] = {"kind": "adapter", "command": "dummy", "protocol": "context_v1"}

        def candidate(source, world, timeout, capture):
            path = self.root / "instances/evaluator" / (self.instances[0]["id"] + ".json")
            path.write_text(path.read_text() + "\n")
            from totem_bench.campaign import _unknown_telemetry
            return scenario_for_instance(self.instances[0]).build_context(world), _unknown_telemetry()

        with patch("totem_bench.campaign._invoke", side_effect=candidate):
            report = self.run_case()
        self.assertFalse(report["summary"]["input_integrity_pass"])
        self.assertEqual(report["summary"]["attempts_total"], 6)
        self.assertEqual(report["summary"]["status_counts"], {"runner_error": 6})
        self.assertEqual(report["summary"]["graded_runs"], 0)

    def test_policy_mismatch_and_mixed_domains_are_refused(self):
        config = deepcopy(self.config)
        config["evaluation"]["evaluator_version"] = "invented"
        with self.assertRaisesRegex(ValueError, "exact evaluation policy"):
            self.run_case(config)
        expense = compile_recipe(recipes("expense")[0])
        export_instance(expense, self.root / "instances")
        self.suite["instance_ids"].append(expense["id"])
        write_json(self.root / "suite.json", self.suite)
        self.config["suite_sha256"] = hashlib.sha256((self.root / "suite.json").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "Mixed scenario"):
            self.run_case()

    def test_reuse_output_is_refused(self):
        self.run_case()
        with self.assertRaisesRegex(ValueError, "new or empty"):
            self.run_case()

    def test_builtin_cannot_masquerade_as_real_abc_or_human_oracle(self):
        config = deepcopy(self.config)
        config["purpose"] = "product_evaluation"
        for arm, role in zip(config["arms"], ("without_totem", "with_totem", "reviewed_oracle")):
            arm["role"] = role
        with self.assertRaisesRegex(ValueError, "Built-in"):
            self.run_case(config)
        config = deepcopy(self.config)
        config["arms"][2]["role"] = "reviewed_oracle"
        with self.assertRaisesRegex(ValueError, "role=diagnostic"):
            self.run_case(config)

    def test_telemetry_envelope_keeps_unknowns_and_budget_confounds(self):
        instance = self.instances[0]
        context = scenario_for_instance(instance).build_context(instance["world"])
        payload = {"context": context, "telemetry": {"input_tokens": 70, "output_tokens": 40,
                   "model_calls": 1, "cost_usd": 0.25, "request_id": "simulated-test-receipt"}}
        self.config["arms"][0]["source"] = self.adapter("print(" + repr(json.dumps(payload)) + ")\n")
        self.config["arms"][0]["source"]["protocol"] = "context_with_telemetry_v1"
        self.config["controls"]["token_budget"] = 100
        report = self.run_case()
        a = report["summary"]["arms"]["A"]
        self.assertEqual(a["model_usage"]["input_tokens"]["complete_total"], 140)
        self.assertEqual(a["token_budget_compliance"], {"exceeded_declared_budget": 2})
        self.assertIsNone(a["model_usage"]["retrieval_calls"]["complete_total"])
        self.assertEqual(report["summary"]["arms"]["B"]["token_budget_compliance"], {"unknown": 2})

    def test_invalid_telemetry_is_a_recorded_invalid_output(self):
        self.config["arms"][0]["source"] = self.adapter("print('{\"context\":{},\"telemetry\":{\"cost_usd\":-1}}')\n")
        self.config["arms"][0]["source"]["protocol"] = "context_with_telemetry_v1"
        report = self.run_case()
        self.assertEqual(report["summary"]["arms"]["A"]["statuses"], {"invalid_output": 2})

    def test_budget_telemetry_survives_invalid_context_and_missing_usage_stays_unknown(self):
        cases = [({"input_tokens": 1000, "output_tokens": 10}, "exceeded_declared_budget"),
                 ({"input_tokens": 50, "output_tokens": 10}, "within_declared_budget"),
                 ({"input_tokens": 50}, "unknown")]
        for index, (telemetry, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                config = deepcopy(self.config)
                config["controls"]["token_budget"] = 100
                payload = {"context": {}, "telemetry": telemetry}
                config["arms"][0]["source"] = self.adapter("print(" + repr(json.dumps(payload)) + ")\n")
                config["arms"][0]["source"]["protocol"] = "context_with_telemetry_v1"
                report = self.run_case(config, f"invalid-budget-{index}")
                arm = report["summary"]["arms"]["A"]
                self.assertEqual(arm["statuses"], {"invalid_output": 2})
                self.assertEqual(arm["token_budget_compliance"], {expected: 2})
                self.assertEqual(arm["model_usage"]["input_tokens"]["complete_total"], 2 * telemetry["input_tokens"])
                self.assertTrue(all(r["grade"] is None for r in report["rows"] if r["arm"] == "A"))
        config = deepcopy(self.config)
        config["controls"]["token_budget"] = 100
        config["arms"][0]["source"] = self.adapter("raise SystemExit(7)\n")
        report = self.run_case(config, "failed-before-budget")
        self.assertEqual(report["summary"]["arms"]["A"]["statuses"], {"adapter_error": 2})
        self.assertEqual(report["summary"]["arms"]["A"]["token_budget_compliance"], {"unknown": 2})

    def test_grader_failure_preserves_actual_execution_without_successful_run(self):
        with patch("totem_bench.scenarios.ScenarioSpec.grade", side_effect=RuntimeError("intentional grader failure")):
            report = self.run_case()
        self.assertEqual(report["summary"]["status_counts"], {"runner_error": 6})
        self.assertEqual(report["summary"]["graded_runs"], 0)
        for row in report["rows"]:
            artifact = self.root / "out" / row["artifact_directory"]
            self.assertTrue((artifact / "context.json").exists())
            execution = json.loads((artifact / "execution.json").read_text())
            self.assertIn("trace", execution)
            self.assertIn("final_state", execution)
            self.assertIn("final_reply", execution)
            actual_calls = sum(e["kind"] == "tool_call" for e in execution["trace"])
            self.assertEqual(actual_calls, row["downstream_tool_calls"])
            if row["instance_id"] == self.instances[0]["id"] and row["arm"] == "B":
                self.assertEqual(actual_calls, 5)
            self.assertIsNone(row["grade"])
            self.assertIsNone(row["run_id"])
        with Store(self.root / "out/benchmark.sqlite3") as store:
            self.assertEqual(len(store.list_attempts()), 6)
            self.assertEqual(store.list_runs(), [])

    def test_manifest_covers_results_database_and_failed_output(self):
        self.config["arms"][0]["source"] = self.adapter("print('not json')\n")
        self.run_case()
        manifest = json.loads((self.root / "out/manifest.json").read_text())
        for name in ("results.json", "benchmark.sqlite3", "attempts.csv", "report.html"):
            self.assertEqual(manifest["artifacts"][name], hashlib.sha256((self.root / "out" / name).read_bytes()).hexdigest())
        self.assertTrue(any(n.endswith("stdout.bin") for n in manifest["artifacts"]))

    def test_html_escapes_labels_and_csv_defuses_formulas(self):
        self.config["arms"][0]["label"] = "=1+1<script>alert(1)</script>"
        self.run_case()
        report = (self.root / "out/report.html").read_text()
        self.assertNotIn("<script>alert(1)</script>", report)
        self.assertIn("&lt;script&gt;", report)
        csv = (self.root / "out/attempts.csv").read_text()
        self.assertIn("'=1+1", csv)

    def product_fixture(self):
        """Synthetic declarations solely for runner tests; not real product evidence."""
        config = deepcopy(self.config)
        config["purpose"] = "product_evaluation"
        folder = self.root / "oracle"
        review = {"status": "human_reviewed", "basis": "public_world_only", "contexts": {}}
        for instance in self.instances:
            world = instance["world"]
            context = scenario_for_instance(instance).build_context(world)
            path = folder / (world["task_id"] + ".json")
            write_json(path, context)
            review["contexts"][world["task_id"]] = {
                "context_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "public_sha256": instance["manifest"]["public_sha256"],
                "reviewer": "synthetic test declaration, not a person",
                "reviewed_at": "2026-01-01T00:00:00+00:00", "source_ids": [r["id"] for r in world["records"]]}
        write_json(self.root / "review.json", review)
        config["review_manifest"] = "review.json"
        # A live subprocess is still only a test double. Provenance is never authenticated.
        source = self.adapter("print('null')\n")
        adapter_sha = hashlib.sha256((self.root / "candidate.py").read_bytes()).hexdigest()
        source["artifacts"] = {str(self.root / "candidate.py"): adapter_sha}
        for arm, role in zip(config["arms"], ("without_totem", "with_totem", "reviewed_oracle")):
            arm["role"] = role
            arm["source"] = deepcopy(source) if arm["id"] != "C" else {"kind": "context_files", "directory": str(folder)}
            arm["provenance"] = {"declaration": "caller_supplied_not_authenticated",
                                 "implementation_sha256": adapter_sha, "evidence_refs": ["unit-test synthetic fixture only"]}
        return config

    def test_product_mode_requires_bound_review_and_keeps_unverified_provenance(self):
        config = self.product_fixture()
        report = self.run_case(config)
        self.assertEqual(report["summary"]["graded_runs"], 2)
        self.assertIsNone(report["summary"]["real_totem_runs"])
        self.assertEqual(report["summary"]["declared_totem_completed_runs"], 0)
        self.assertFalse(report["summary"]["product_identity_verified"])
        self.assertFalse(report["summary"]["human_review_verified"])
        self.assertFalse(report["summary"]["formal_gate2_pass"])

    def test_product_oracle_rejects_wrong_public_material_and_hidden_evidence(self):
        for case in ("hash", "evidence", "missing_review"):
            with self.subTest(case=case):
                config = self.product_fixture()
                review = json.loads((self.root / "review.json").read_text())
                record = next(iter(review["contexts"].values()))
                if case == "hash":
                    record["public_sha256"] = "0" * 64
                elif case == "evidence":
                    record["source_ids"].append("hidden-gold-source")
                else:
                    del config["review_manifest"]
                write_json(self.root / "review.json", review)
                with self.assertRaises(ValueError):
                    self.run_case(config, case)

    def test_config_source_file_changes_are_frozen_inputs(self):
        self.config["arms"][0]["source"] = {"kind": "adapter", "command": "dummy", "protocol": "context_v1"}
        source = self.root / "config.json"
        write_json(source, self.config)

        def candidate(*args):
            source.write_text(source.read_text() + "\n")
            from totem_bench.campaign import _unknown_telemetry
            return scenario_for_instance(self.instances[0]).build_context(args[1]), _unknown_telemetry()

        with patch("totem_bench.campaign._invoke", side_effect=candidate):
            report = run_campaign(self.config, self.root / "out", base_dir=self.root, config_source_path=source)
        self.assertFalse(report["summary"]["input_integrity_pass"])
        self.assertEqual(report["summary"]["graded_runs"], 0)

    def test_product_adapter_digest_is_verified_before_any_invocation(self):
        config = self.product_fixture()
        (self.root / "candidate.py").write_text("print('{}')\n")
        with self.assertRaisesRegex(InputChangedError, "artifact"):
            self.run_case(config)


if __name__ == "__main__":
    unittest.main()
