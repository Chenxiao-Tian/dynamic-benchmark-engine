"""Integration boundaries for independently versioned scenario providers.

These checks exercise the shared runner and persistence with expense semantics,
while retaining frozen rescheduling fixtures and rejecting incomparable suites.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from totem_bench.cli import (
    _evaluation_policy, _summarize, evaluate_instance, export_instance, main,
)
from totem_bench.core import canonical_json
from totem_bench import generator as rescheduling
from totem_bench import scenarios
from totem_bench.storage import Store


ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "examples" / "adapter_stdio.py"


class ScenarioIntegrationTests(unittest.TestCase):
    def cli(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def expense(self, name="baseline", seed=0):
        recipe = next(r for r in scenarios.recipes("expense")
                      if r["id"] == "expense." + name)
        return scenarios.compile_recipe(recipe, seed)

    def write_suite(self, base, instances, policy=None):
        for instance in instances:
            export_instance(instance, base / "input")
        suite = {
            "id": "scenario-integration-suite", "version": "1.0.0",
            "split": "development",
            "instance_ids": [i["id"] for i in instances],
            "evaluation": (scenarios.evaluation_policy(instances)
                           if policy is None else policy),
        }
        path = base / "suite.json"
        path.write_text(json.dumps(suite), encoding="utf-8")
        return suite, path

    def assert_failed_attempt(self, output, status):
        attempt = json.loads((output / "attempt.json").read_text(encoding="utf-8"))
        self.assertEqual(attempt["status"], status)
        self.assertIsNone(attempt["run_id"])
        self.assertFalse((output / "run.json").exists())
        report = json.loads((output / "results.json").read_text(encoding="utf-8"))
        self.assertEqual(report["runs"], [])
        self.assertEqual(report["summary"]["attempts"]["total"], 1)
        self.assertEqual(report["summary"]["evaluation"],
                         scenarios.get_scenario("expense").evaluation_policy())
        with Store(output / "benchmark.sqlite3") as store:
            self.assertEqual(store.list_runs(), [])
            self.assertEqual(len(store.list_attempts()), 1)
            self.assertEqual(store.list_attempts()[0]["status"], status)

    def test_old_frozen_instance_and_public_export_are_unchanged(self):
        frozen = None
        for path in (ROOT / "artifacts" / "demo" / "instances" / "evaluator").glob("*.json"):
            candidate = json.loads(path.read_text(encoding="utf-8"))
            if candidate["recipe"]["id"] == "dinner.baseline" and candidate["seed"] == 0:
                frozen = candidate
                break
        self.assertIsNotNone(frozen, "Committed v1.1 fixture must remain available")
        fresh = scenarios.compile_recipe(frozen["recipe"], frozen["seed"])
        self.assertEqual(canonical_json(fresh), canonical_json(frozen))
        self.assertEqual(fresh["manifest"]["generator_version"], "1.1.0")
        self.assertEqual(scenarios.validate_instance(frozen), [])
        self.assertEqual(scenarios.public_world(frozen), rescheduling.public_world(frozen))
        self.assertEqual(scenarios.recipes("rescheduling"), rescheduling.recipes())
        self.assertEqual(_evaluation_policy(), _evaluation_policy(frozen))
        self.assertTrue(evaluate_instance(frozen)[2]["passed"])

    def test_registered_catalogs_are_unique_and_policies_are_independent(self):
        descriptions = scenarios.list_scenarios()
        self.assertEqual({row["id"] for row in descriptions}, {"dinner", "meeting", "expense"})
        components = scenarios.catalog()
        keys = [(c["id"], c["version"]) for c in components]
        self.assertEqual(len(keys), len(set(keys)))
        recipes = scenarios.recipes()
        keys = [(r["id"], r["version"]) for r in recipes]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(scenarios.catalog("rescheduling"), rescheduling.catalog())
        expense_policy = scenarios.get_scenario("expense").evaluation_policy()
        self.assertNotEqual(expense_policy, _evaluation_policy())
        self.assertEqual(expense_policy["controller"], "expense-fixed-v1")
        self.assertEqual(expense_policy["evaluator_version"], "expense-1.0.0")
        before = scenarios.list_scenarios()
        with self.assertRaisesRegex(ValueError, "already registered"):
            scenarios.register_scenario(scenarios.get_scenario("expense"))
        self.assertEqual(scenarios.list_scenarios(), before)

    def test_unknown_scenarios_do_not_fall_back_to_a_provider(self):
        with self.assertRaisesRegex(ValueError, "Unknown scenario"):
            scenarios.compile_recipe({"id": "bad", "scenario": "unregistered"})
        with self.assertRaisesRegex(ValueError, "Unknown scenario"):
            scenarios.build_context({"scenario": "unregistered"})
        instance = self.expense()
        instance["recipe"]["scenario"] = "unregistered"
        self.assertTrue(scenarios.validate_instance(instance))
        self.assertFalse(scenarios.is_blind_safe(instance))
        with self.assertRaisesRegex(ValueError, "Unknown scenario"):
            scenarios.public_world(instance)
        with self.assertRaises(ValueError):
            evaluate_instance(instance)

    def test_hidden_expense_variants_keep_the_same_public_adapter_input(self):
        baseline = self.expense()
        hidden = [self.expense("already_submitted"), self.expense("submission_failure")]
        for instance in hidden:
            with self.subTest(recipe=instance["recipe"]["id"]):
                self.assertEqual(scenarios.public_world(instance), scenarios.public_world(baseline))
                self.assertEqual(instance["world"]["task_id"], baseline["world"]["task_id"])
                self.assertNotEqual(instance["id"], baseline["id"])
        with tempfile.TemporaryDirectory() as tmp:
            paths = [export_instance(i, tmp) for i in [baseline, *hidden]]
            self.assertEqual(len({p["public"] for p in paths}), 1)
            self.assertEqual(len({p["evaluator"] for p in paths}), 3)

    def test_expense_cli_store_report_and_sql_export_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            code, stdout, stderr = self.cli([
                "generate", "--recipe-id", "expense.corrected_duplicate", "--seed", "3",
                "--out", str(base / "input"),
            ])
            self.assertEqual(code, 0, stderr)
            generated = json.loads(stdout)
            private_file = generated["files"]["evaluator"]
            public = json.loads(Path(generated["files"]["public"]).read_text(encoding="utf-8"))
            self.assertEqual(public["scenario"], "expense")
            self.assertFalse({"gold", "environment", "recipe", "manifest", "seed"} & public.keys())
            code, stdout, stderr = self.cli(["validate", private_file])
            self.assertEqual(code, 0, stderr)
            self.assertTrue(json.loads(stdout)["valid"])
            output = base / "run"
            code, _, stderr = self.cli(["run", "--instance", private_file, "--out", str(output)])
            self.assertEqual(code, 0, stderr)
            run = json.loads((output / "run.json").read_text(encoding="utf-8"))
            self.assertTrue(run["grade"]["passed"])
            self.assertEqual(run["execution"]["outcome"], "submitted")
            self.assertEqual(run["context"]["total_cents"], 23000)
            self.assertEqual(len(run["context"]["items"]), 2)
            self.assertEqual(run["config"]["controller"], "expense-fixed-v1")
            frozen = json.loads(Path(private_file).read_text(encoding="utf-8"))
            with Store(output / "benchmark.sqlite3") as store:
                self.assertEqual(store.get_instance(frozen["id"]), frozen)
                self.assertEqual(store.get_run(run["id"]), run)
                attempt = store.list_attempts()[0]
                self.assertEqual(attempt["status"], "finished")
                self.assertEqual(attempt["run_id"], run["id"])
            html = (output / "report.html").read_text(encoding="utf-8")
            encoded = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
            self.assertIsNotNone(encoded)
            report = json.loads(encoded.group(1))
            self.assertEqual(report["summary"]["scenarios"], ["expense"])
            self.assertEqual(report["runs"][0], run)
            self.assertEqual(report["summary"]["scenario_definitions"][0]["id"], "expense")
            code, _, stderr = self.cli([
                "export-postgres", "--database", str(output / "benchmark.sqlite3"),
                "--out", str(base / "sql"),
            ])
            self.assertEqual(code, 0, stderr)
            manifest = json.loads((base / "sql" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["source_counts"]["totem_benchmark.dynamic_runs"], 1)
            self.assertEqual(manifest["source_counts"]["totem_benchmark.dynamic_attempts"], 1)
            for entry in manifest["files"]:
                content = (base / "sql" / entry["path"]).read_bytes()
                self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])

    def test_expense_external_json_and_stdio_both_use_the_domain_contract(self):
        instance = self.expense("corrected_duplicate")
        for source in ("json", "stdio"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(instance, base / "input")
                if source == "json":
                    context = scenarios.build_context(scenarios.public_world(instance))
                    context_file = base / "context.json"
                    context_file.write_text(json.dumps(context), encoding="utf-8")
                    arguments = ["--context", str(context_file)]
                else:
                    arguments = ["--adapter-command", shlex.join([sys.executable, str(ADAPTER)])]
                output = base / "run"
                code, _, stderr = self.cli([
                    "run", "--instance", paths["evaluator"], *arguments, "--out", str(output),
                ])
                self.assertEqual(code, 0, stderr)
                run = json.loads((output / "run.json").read_text(encoding="utf-8"))
                self.assertTrue(run["grade"]["passed"])
                self.assertEqual(run["context"]["scenario"], "expense")
                self.assertEqual(run["mode"], "external_context" if source == "json" else "external_adapter")

    def test_expense_null_outputs_are_failed_attempts_without_reference_fallback(self):
        instance = self.expense()
        for source in ("json", "stdio"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(instance, base / "input")
                if source == "json":
                    source_file = base / "context.json"
                    source_file.write_text("null", encoding="utf-8")
                    arguments = ["--context", str(source_file)]
                else:
                    source_file = base / "adapter.py"
                    source_file.write_text('print("null")\n', encoding="utf-8")
                    arguments = ["--adapter-command", shlex.join([sys.executable, str(source_file)])]
                output = base / "run"
                with patch("totem_bench.domains.expense_context.build_context",
                           side_effect=AssertionError("must not substitute a reference Context")):
                    code, _, stderr = self.cli([
                        "run", "--instance", paths["evaluator"], *arguments, "--out", str(output),
                    ])
                self.assertEqual(code, 2, stderr)
                self.assert_failed_attempt(output, "invalid_output")

    def test_expense_adapter_timeout_and_exit_keep_attempts(self):
        instance = self.expense()
        cases = [
            ("adapter_timeout", "import time\ntime.sleep(1)\n", "0.03"),
            ("adapter_error", "raise SystemExit(7)\n", "2"),
        ]
        for status, script, timeout in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(instance, base / "input")
                adapter = base / "adapter.py"
                adapter.write_text(script, encoding="utf-8")
                output = base / "run"
                code, _, stderr = self.cli([
                    "run", "--instance", paths["evaluator"], "--adapter-command",
                    shlex.join([sys.executable, str(adapter)]), "--adapter-timeout", timeout,
                    "--out", str(output),
                ])
                self.assertEqual(code, 2, stderr)
                self.assert_failed_attempt(output, status)

    def test_expense_suite_replay_has_frozen_policy_and_all_attempts(self):
        instances = [self.expense("corrected_duplicate"), self.expense("submission_failure")]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            suite, path = self.write_suite(base, instances)
            output = base / "replay"
            code, _, stderr = self.cli([
                "run-suite", "--suite", str(path), "--instances", str(base / "input/evaluator"),
                "--adapter-command", shlex.join([sys.executable, str(ADAPTER)]), "--out", str(output),
            ])
            self.assertEqual(code, 0, stderr)
            report = json.loads((output / "results.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["evaluation"], suite["evaluation"])
            self.assertEqual(report["summary"]["attempts"]["statuses"], {"finished": 2})
            self.assertTrue(all(r["grade"]["passed"] for r in report["runs"]))
            self.assertEqual({r["execution"]["outcome"] for r in report["runs"]},
                             {"submitted", "submission_failed"})
            with Store(output / "benchmark.sqlite3") as store:
                self.assertEqual(len(store.list_attempts(suite["id"], suite["version"])), 2)
                self.assertEqual(len(store.list_runs(suite["id"], suite["version"])), 2)
            code, _, stderr = self.cli([
                "report", str(output / "results.json"), "--out", str(base / "report-again.html"),
            ])
            self.assertEqual(code, 0, stderr)
            self.assertEqual((output / "report.html").read_bytes(), (base / "report-again.html").read_bytes())

    def test_wrong_expense_suite_policy_is_rejected_before_calling_adapter(self):
        instance = self.expense()
        for key in ("evaluator_version", "score_profile", "controller"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                policy = _evaluation_policy(instance)
                policy[key] = "incorrect-policy"
                _, path = self.write_suite(base, [instance], policy)
                output = base / "run"
                with patch("totem_bench.cli.invoke_adapter") as invoke:
                    code, _, stderr = self.cli([
                        "run-suite", "--suite", str(path), "--instances", str(base / "input/evaluator"),
                        "--adapter-command", "must-not-run", "--out", str(output),
                    ])
                self.assertEqual(code, 2, stderr)
                self.assertIn("pin", stderr)
                invoke.assert_not_called()
                self.assertFalse(output.exists())

    def test_mixed_domain_suite_and_grade_aggregation_are_rejected(self):
        dinner = scenarios.compile_recipe(rescheduling.recipes()[0])
        expense = self.expense()
        with self.assertRaisesRegex(ValueError, "Mixed scenario evaluation policies"):
            scenarios.evaluation_policy([dinner, expense])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _, path = self.write_suite(base, [dinner, expense], _evaluation_policy(dinner))
            output = base / "run"
            with patch("totem_bench.cli.invoke_adapter") as invoke:
                code, _, stderr = self.cli([
                    "run-suite", "--suite", str(path), "--instances", str(base / "input/evaluator"),
                    "--adapter-command", "must-not-run", "--out", str(output),
                ])
            self.assertEqual(code, 2, stderr)
            self.assertIn("Mixed scenario evaluation policies", stderr)
            invoke.assert_not_called()
            self.assertFalse(output.exists())
        runs = []
        for instance in (dinner, expense):
            _, _, grade = evaluate_instance(instance)
            runs.append({"mode": "reference", "run_kind": "framework_verification", "grade": grade,
                         "config": _evaluation_policy(instance)})
        with self.assertRaisesRegex(ValueError, "Cannot aggregate mixed"):
            _summarize(runs)

    def test_wrong_diagnostic_mode_is_rejected_before_a_campaign_starts(self):
        cases = [(scenarios.compile_recipe(rescheduling.recipes()[0]), "stale_receipts"),
                 (self.expense(), "native_calendar")]
        for instance, mode in cases:
            with self.subTest(scenario=instance["recipe"]["scenario"]), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(instance, base / "input")
                output = base / "run"
                code, _, stderr = self.cli([
                    "run", "--instance", paths["evaluator"], "--mode", mode, "--out", str(output),
                ])
                self.assertEqual(code, 2, stderr)
                self.assertIn("not supported by scenario", stderr)
                self.assertFalse(output.exists())

    def test_expense_demo_uses_its_own_recipes_and_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "expense-demo"
            code, _, stderr = self.cli([
                "demo", "--scenario", "expense", "--seeds", "0", "--modes", "reference",
                "--out", str(output),
            ])
            self.assertEqual(code, 0, stderr)
            report = json.loads((output / "results.json").read_text(encoding="utf-8"))
            expected = len(scenarios.recipes("expense"))
            self.assertEqual(report["summary"]["scenarios"], ["expense"])
            self.assertEqual(report["summary"]["instances"], expected)
            self.assertEqual(report["summary"]["attempts"]["statuses"], {"finished": expected})
            self.assertEqual(len(report["runs"]), expected)
            self.assertTrue(all(run["grade"]["passed"] for run in report["runs"]))
            self.assertEqual(report["summary"]["evaluation"],
                             scenarios.get_scenario("expense").evaluation_policy())


if __name__ == "__main__":
    unittest.main()
