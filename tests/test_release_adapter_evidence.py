"""Audit actual local mock-adapter captures; these are never product results."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile
import unittest

from totem_bench.campaign import _summary, make_framework_config, run_campaign
from totem_bench.cli import export_instance
from totem_bench.core import digest, write_json
from totem_bench.release_gate import audit_campaign, read, sha, verify_snapshot
from totem_bench.scenarios import compile_recipe, evaluation_policy, recipes, scenario_for_instance


@unittest.skipUnless(os.name == "posix", "External adapter execution requires POSIX")
class AdapterEvidenceAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        selected = [r for r in recipes("dinner") if r["id"] in {"dinner.baseline", "dinner.missing_date"}]
        cls.instances = [compile_recipe(recipe) for recipe in selected]
        assert len(cls.instances) == 2
        lookup = {}
        for instance in cls.instances:
            export_instance(instance, cls.root / "instances")
            spec = scenario_for_instance(instance)
            world = spec.public_world(instance)
            lookup[world["task_id"]] = spec.build_context(world)
        suite = {"id": "local-mock-adapter-audit", "version": "1.0.0", "split": "development",
                 "instance_ids": [i["id"] for i in cls.instances], "evaluation": evaluation_policy(cls.instances)}
        # Deliberately non-pretty bytes test the source-byte preservation fix.
        cls.suite_raw = json.dumps(suite, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        (cls.root / "suite.json").write_bytes(cls.suite_raw)
        cls.config = make_framework_config(cls.root / "suite.json", cls.root / "instances/evaluator",
                                           ["native_calendar", "reference", "latest_message"])
        cls.config["controls"]["token_budget"] = 100
        cls.telemetry = {"input_tokens": 200, "output_tokens": 100, "model_calls": 1,
                         "retrieval_calls": 1, "cost_usd": 0.01, "request_id": "local-mock-not-a-Totem-call"}
        prelude = "import json,sys\nlookup=" + repr(lookup) + "\nworld=json.load(sys.stdin)\n"
        success = "print(json.dumps({'context':lookup[world['task_id']], 'telemetry':" + repr(cls.telemetry) + "}))\n"
        script = cls.root / "local_mock_adapter.py"
        script.write_text(prelude + success, encoding="utf-8")
        cls.config["arms"][1]["source"] = {"kind": "adapter", "protocol": "context_with_telemetry_v1",
            "command": shlex.join([sys.executable, str(script)])}
        cls.config["arms"][1]["label"] = "local_mock_only"
        cls.policy = cls.policy_for(cls.config)
        cls.source = cls.root / "successful-campaign"
        run_campaign(cls.config, cls.source)
        cls.anchor = sha(cls.source / "manifest.json")

        failed_id = next(i["world"]["task_id"] for i in cls.instances if i["recipe"]["id"] == "dinner.missing_date")
        failing = cls.root / "local_mock_failure_adapter.py"
        failing.write_text(prelude + "if world['task_id']==" + repr(failed_id) + ":\n print('intentional local mock failure',file=sys.stderr)\n sys.exit(7)\n" + success,
                           encoding="utf-8")
        failure_config = deepcopy(cls.config)
        failure_config["arms"][1]["source"]["command"] = shlex.join([sys.executable, str(failing)])
        cls.failure_policy = cls.policy_for(failure_config, failure=True)
        cls.failure_source = cls.root / "failure-campaign"
        run_campaign(failure_config, cls.failure_source)
        cls.failure_anchor = sha(cls.failure_source / "manifest.json")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @staticmethod
    def policy_for(config, *, failure=False):
        # Declared before each actual mock campaign. These are engineering-test
        # thresholds, not a production SLO or a claimed budget-compliant product.
        return {"schema_version": "1.0", "scope": "engineering", "policy_id": "local-mock-audit-regression-only",
                "frozen_at": datetime.now(timezone.utc).isoformat(), "campaign_config_sha256": digest(config),
                "suite_sha256": config["suite_sha256"], "target_arm": "B", "min_public_worlds": 2,
                "min_repetitions": 1, "min_all_required_pass_rate": 0.5 if failure else 1.0,
                "max_ungraded_rate": 0.5 if failure else 0.0, "max_critical_failures": 0,
                "max_p95_seconds": None, "max_total_cost_usd": None if failure else 1.0,
                "require_complete_usage": not failure}

    def copy(self, source=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "campaign"
        shutil.copytree(source or self.source, root)
        return root

    @staticmethod
    def rehash(root):
        manifest = read(root / "manifest.json")
        manifest["artifacts"] = {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*"))
                                 if p.is_file() and p != root / "manifest.json"}
        write_json(root / "manifest.json", manifest)
        return sha(root / "manifest.json")

    @staticmethod
    def target(root, *, failed=False):
        rows = read(root / "results.json")["rows"]
        return next(row for row in rows if row["arm"] == "B" and (row["status"] != "finished") == failed)

    @staticmethod
    def replace_stdout(folder, envelope):
        raw = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        (folder / "stdout.bin").write_bytes(raw)
        receipt = read(folder / "stdio.json")
        receipt["stdout_bytes"] = receipt["stdout_retained_bytes"] = len(raw)
        receipt["stdout_sha256"] = receipt["stdout_retained_sha256"] = hashlib.sha256(raw).hexdigest()
        write_json(folder / "stdio.json", receipt)

    def test_intact_mock_schema2_capture_passes_engineering_audit_only(self):
        result = audit_campaign(self.source, manifest_sha256=self.anchor, policy=self.policy)
        self.assertEqual(result["status"], "engineering_pass")
        self.assertFalse(result["commercial_release_approved"])
        self.assertEqual(result["measurements"]["attempts"], 2)
        self.assertEqual(result["measurements"]["public_worlds"], 2)
        self.assertEqual(result["measurements"]["total_cost_usd"], 0.02)
        for row in read(self.source / "results.json")["rows"]:
            if row["arm"] != "B":
                continue
            receipt = read(self.source / row["artifact_directory"] / "stdio.json")
            self.assertEqual(receipt["capture_schema_version"], "2")
            self.assertEqual(receipt["returncode"], 0)
            self.assertTrue(receipt["capture_complete"])
            self.assertEqual(row["token_budget_compliance"], "exceeded_declared_budget")

    def test_minified_frozen_suite_is_byte_identical_and_auditable(self):
        self.assertEqual((self.source / "suite.json").read_bytes(), self.suite_raw)
        self.assertEqual(sha(self.source / "suite.json"), self.config["suite_sha256"])
        verify_snapshot(self.source, self.anchor)

    def test_deleting_any_capture_file_and_rehashing_is_rejected(self):
        for name in ("stdout.bin", "stderr.bin", "stdio.json"):
            with self.subTest(file=name):
                root = self.copy()
                row = self.target(root)
                (root / row["artifact_directory"] / name).unlink()
                with self.assertRaises((ValueError, OSError)):
                    verify_snapshot(root, self.rehash(root))

    def test_rehashed_stdout_telemetry_must_match_recorded_usage(self):
        root = self.copy()
        folder = root / self.target(root)["artifact_directory"]
        envelope = json.loads((folder / "stdout.bin").read_bytes())
        envelope["telemetry"]["input_tokens"] += 1
        self.replace_stdout(folder, envelope)
        with self.assertRaisesRegex(ValueError, "telemetry differs"):
            verify_snapshot(root, self.rehash(root))

    def test_rehashed_stdout_context_must_match_recorded_context(self):
        root = self.copy()
        folder = root / self.target(root)["artifact_directory"]
        envelope = json.loads((folder / "stdout.bin").read_bytes())
        envelope["context"]["status"] = "invented-context-from-other-attempt"
        self.replace_stdout(folder, envelope)
        with self.assertRaisesRegex(ValueError, "Context differs"):
            verify_snapshot(root, self.rehash(root))

    def test_stale_within_budget_label_surviving_summary_rehash_is_rejected(self):
        root = self.copy()
        report = read(root / "results.json")
        row = next(row for row in report["rows"] if row["arm"] == "B")
        self.assertGreater(row["usage"]["input_tokens"] + row["usage"]["output_tokens"], report["config"]["controls"]["token_budget"])
        row["token_budget_compliance"] = "within_declared_budget"
        write_json(root / row["artifact_directory"] / "measurement.json", row)
        report["summary"] = _summary(report["rows"], report["config"], [])
        write_json(root / "results.json", report)
        write_json(root / "summary.json", report["summary"])
        with self.assertRaisesRegex(ValueError, "token budget label differs"):
            verify_snapshot(root, self.rehash(root))

    def test_finished_attempt_cannot_claim_incomplete_capture(self):
        root = self.copy()
        folder = root / self.target(root)["artifact_directory"]
        receipt = read(folder / "stdio.json")
        receipt["capture_complete"] = False
        write_json(folder / "stdio.json", receipt)
        with self.assertRaisesRegex(ValueError, "incomplete transport evidence|Capture completeness contradiction"):
            verify_snapshot(root, self.rehash(root))

    def test_complete_untruncated_stream_cannot_claim_unretained_observed_bytes(self):
        root = self.copy()
        folder = root / self.target(root)["artifact_directory"]
        receipt = read(folder / "stdio.json")
        receipt["stdout_bytes"] += 1000
        receipt["stdout_sha256"] = "f" * 64
        write_json(folder / "stdio.json", receipt)
        with self.assertRaises(ValueError):
            verify_snapshot(root, self.rehash(root))

    def test_failed_attempt_is_retained_audited_and_needs_capture_files(self):
        result = audit_campaign(self.failure_source, manifest_sha256=self.failure_anchor, policy=self.failure_policy)
        self.assertEqual(result["status"], "engineering_pass")
        self.assertEqual(result["measurements"]["attempts"], 2)
        self.assertEqual(result["measurements"]["ungraded"], 1)
        self.assertFalse(result["commercial_release_approved"])
        root = self.copy(self.failure_source)
        row = self.target(root, failed=True)
        self.assertEqual(row["status"], "adapter_error")
        folder = root / row["artifact_directory"]
        self.assertEqual(read(folder / "stdio.json")["returncode"], 7)
        self.assertIn(b"intentional local mock failure", (folder / "stderr.bin").read_bytes())
        (folder / "stderr.bin").unlink()
        with self.assertRaises((ValueError, OSError)):
            verify_snapshot(root, self.rehash(root))


if __name__ == "__main__":
    unittest.main()
