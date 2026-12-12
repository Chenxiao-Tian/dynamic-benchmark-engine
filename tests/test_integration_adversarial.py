"""Independent checks of the revised CLI/attempt-ledger boundary."""
import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from totem_bench.cli import AdapterError, _evaluation_policy, evaluate_instance, export_instance, main
from totem_bench.context import build_context
from totem_bench.generator import compile_recipe, recipes
from totem_bench.storage import Store


def instance(name="dinner.baseline"):
    return compile_recipe(next(r for r in recipes() if r["id"] == name))


def cli(argv):
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(argv)
    return code, stdout.getvalue(), stderr.getvalue()


class AdversarialCLIBoundary(unittest.TestCase):
    def test_explicit_empty_external_source_is_never_reference(self):
        cases = [("--context", "external_context", "invalid_output"),
                 ("--adapter-command", "external_adapter", "adapter_error")]
        for option, mode, status in cases:
            for kind in ("framework_verification", "real_totem"):
                with self.subTest(option=option, kind=kind), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    paths = export_instance(instance(), root / "input")
                    output = root / "run"
                    with patch("totem_bench.context.build_context", side_effect=AssertionError("reference substitution forbidden")):
                        code, _, _ = cli(["run", "--instance", paths["evaluator"], option, "", "--run-kind", kind, "--out", str(output)])
                    self.assertEqual(code, 2)
                    with Store(output / "benchmark.sqlite3") as store:
                        attempts = store.list_attempts()
                        self.assertEqual(len(attempts), 1)
                        self.assertEqual(attempts[0]["status"], status)
                        self.assertEqual(attempts[0]["mode"], mode)
                        self.assertEqual(attempts[0]["run_kind"], kind)
                        self.assertIsNone(attempts[0]["run_id"])
                        self.assertEqual(store.list_runs(), [])
                    self.assertFalse((output / "run.json").exists())

    def test_api_empty_adapter_command_is_an_error_not_a_default(self):
        with patch("totem_bench.context.build_context", side_effect=AssertionError("reference substitution forbidden")):
            with self.assertRaises(AdapterError):
                evaluate_instance(instance(), adapter_command="")

    def test_missing_executable_null_and_non_utf8_output_are_recorded(self):
        cases = [("missing", None, "adapter_error"),
                 ("null", 'print("null")\n', "invalid_output"),
                 ("encoding", 'import os\nos.write(1, b"\\xff")\n', "adapter_error")]
        for name, body, status in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                paths = export_instance(instance(), root / "input")
                adapter = root / "adapter.py"
                if body is None:
                    command = str(root / "nonexistent_executable")
                else:
                    adapter.write_text(body, encoding="utf-8")
                    command = shlex.join([sys.executable, str(adapter)])
                output = root / "out"
                code, _, _ = cli(["run", "--instance", paths["evaluator"], "--adapter-command", command,
                                   "--run-kind", "real_totem", "--out", str(output)])
                self.assertEqual(code, 2)
                with Store(output / "benchmark.sqlite3") as store:
                    attempts = store.list_attempts()
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(attempts[0]["status"], status)
                    self.assertEqual(store.summary()["grades"], 0)
                    self.assertEqual(store.list_runs(), [])

    def test_suite_continues_after_null_output_with_pinned_config(self):
        values = [instance(), instance("meeting.baseline")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for value in values:
                export_instance(value, root / "input")
            suite = {"id": "adversarial-null-suite", "version": "1.1.0",
                     "instance_ids": [v["id"] for v in values], "evaluation": _evaluation_policy()}
            suite_path = root / "suite.json"
            suite_path.write_text(json.dumps(suite), encoding="utf-8")
            output = root / "out"
            returns = iter([None, build_context(values[1]["world"])])
            with patch("totem_bench.cli.invoke_adapter", side_effect=lambda *args: next(returns)):
                code, _, _ = cli(["run-suite", "--suite", str(suite_path), "--instances", str(root / "input/evaluator"),
                                   "--adapter-command", "test-only", "--run-kind", "real_totem", "--out", str(output)])
            self.assertEqual(code, 2)
            result = json.loads((output / "results.json").read_text())
            self.assertEqual(result["summary"]["attempts"]["statuses"], {"invalid_output": 1, "finished": 1})
            self.assertEqual(len(result["runs"]), 1)
            self.assertEqual(result["runs"][0]["instance_id"], values[1]["id"])
            self.assertTrue(result["runs"][0]["grade"]["passed"])
            for attempt in result["attempts"]:
                for key, expected in suite["evaluation"].items():
                    self.assertEqual(attempt["config"][key], expected)
            with Store(output / "benchmark.sqlite3") as store:
                self.assertEqual(store.summary()["attempts"], 2)
                self.assertEqual(store.summary()["grades"], 1)

    def test_wrong_suite_evaluation_policy_is_rejected_before_invocation(self):
        value = instance()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            export_instance(value, root / "input")
            policy = deepcopy(_evaluation_policy())
            policy["evaluator_version"] = "0.0.0"
            suite = {"id": "wrong-policy", "version": "1.0.0", "instance_ids": [value["id"]], "evaluation": policy}
            suite_path = root / "suite.json"
            suite_path.write_text(json.dumps(suite), encoding="utf-8")
            with patch("totem_bench.cli.invoke_adapter") as adapter:
                code, _, stderr = cli(["run-suite", "--suite", str(suite_path), "--instances", str(root / "input/evaluator"),
                                       "--adapter-command", "test-only", "--out", str(root / "out")])
            self.assertEqual(code, 2)
            self.assertIn("pin", stderr)
            adapter.assert_not_called()
            self.assertFalse((root / "out/benchmark.sqlite3").exists())

    def test_failed_output_directory_cannot_be_reused_as_a_success(self):
        value = instance()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = export_instance(value, root / "input")
            context_path = root / "context.json"
            context_path.write_text("null", encoding="utf-8")
            output = root / "out"
            argv = ["run", "--instance", paths["evaluator"], "--context", str(context_path), "--out", str(output)]
            self.assertEqual(cli(argv)[0], 2)
            saved = {name: (output / name).read_bytes() for name in ("attempt.json", "results.json", "summary.json")}
            context_path.write_text(json.dumps(build_context(value["world"])), encoding="utf-8")
            code, _, stderr = cli(argv)
            self.assertEqual(code, 2)
            self.assertIn("choose a new --out", stderr)
            for name, data in saved.items():
                self.assertEqual((output / name).read_bytes(), data)
            self.assertFalse((output / "run.json").exists())
            with Store(output / "benchmark.sqlite3") as store:
                self.assertEqual(len(store.list_attempts()), 1)
                self.assertEqual(store.summary()["grades"], 0)

    def test_interrupted_candidate_leaves_started_attempt_without_grade(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = export_instance(instance(), root / "input")
            output = root / "out"
            with patch("totem_bench.cli.invoke_adapter", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    cli(["run", "--instance", paths["evaluator"], "--adapter-command", "test-only", "--out", str(output)])
            with Store(output / "benchmark.sqlite3") as store:
                attempts = store.list_attempts()
                self.assertEqual(len(attempts), 1)
                self.assertEqual(attempts[0]["status"], "started")
                self.assertIsNone(attempts[0]["run_id"])
                self.assertEqual(store.summary()["grades"], 0)


if __name__ == "__main__":
    unittest.main()
