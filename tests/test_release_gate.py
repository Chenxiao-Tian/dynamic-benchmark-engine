"""Real campaign audit, evidence substitution and release-blocking regressions."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

from totem_bench.campaign import make_framework_config, run_campaign
from totem_bench.cli import export_instance
from totem_bench.core import digest, write_json
from totem_bench.release_gate import audit_campaign, main, read, sha, verify_snapshot
from totem_bench.scenarios import compile_recipe, evaluation_policy, recipes
from totem_bench.storage import Store, StoreError


class ReleaseAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        selected = [r for r in recipes("dinner") if r["id"] in {"dinner.reinstated", "dinner.reinstated_race"}]
        cls.instances = [compile_recipe(r) for r in selected]
        assert len(cls.instances) == 2
        for instance in cls.instances:
            export_instance(instance, cls.root / "instances")
        write_json(cls.root / "suite.json", {"id": "audit-regression", "version": "1.0.0", "split": "development",
            "instance_ids": [i["id"] for i in cls.instances], "evaluation": evaluation_policy(cls.instances)})
        cls.config = make_framework_config(cls.root / "suite.json", cls.root / "instances/evaluator",
            ["native_calendar", "reference", "latest_message"], repetitions=2)
        cls.policy = {"schema_version": "1.0", "scope": "engineering", "policy_id": "fixture-not-production-SLO",
            "frozen_at": datetime.now(timezone.utc).isoformat(), "campaign_config_sha256": digest(cls.config),
            "suite_sha256": cls.config["suite_sha256"], "target_arm": "B", "min_public_worlds": 1,
            "min_repetitions": 2, "min_all_required_pass_rate": 1.0, "max_ungraded_rate": 0.0,
            "max_critical_failures": 0, "max_p95_seconds": None, "max_total_cost_usd": None,
            "require_complete_usage": False}
        cls.source = cls.root / "frozen"
        run_campaign(cls.config, cls.source)
        cls.anchor = sha(cls.source / "manifest.json")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def copy(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "campaign"
        shutil.copytree(self.source, path)
        return path

    def rehash(self, root):
        manifest = read(root / "manifest.json")
        manifest["artifacts"] = {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*"))
            if p.is_file() and p != root / "manifest.json"}
        write_json(root / "manifest.json", manifest)
        return sha(root / "manifest.json")

    def test_real_campaign_replay_and_read_only_snapshot(self):
        before = {p.name for p in self.source.iterdir()}
        result = audit_campaign(self.source, manifest_sha256=self.anchor, policy=self.policy)
        self.assertEqual(result["status"], "engineering_pass")
        self.assertTrue(result["machine_checks_passed"])
        self.assertFalse(result["commercial_release_approved"])
        self.assertEqual(result["measurements"]["attempts"], 4)
        self.assertEqual(result["measurements"]["public_worlds"], 1)  # Two hidden variants are one world.
        self.assertIsNone(result["measurements"]["independent_semantic_tasks"])
        self.assertIsNone(result["measurements"]["total_cost_usd"])
        self.assertEqual(before, {p.name for p in self.source.iterdir()})
        self.assertEqual(sha(self.source / "manifest.json"), self.anchor)

    def test_read_only_store_never_migrates_creates_or_writes(self):
        root = self.copy()
        db = root / "benchmark.sqlite3"
        original = sha(db)
        with Store(db, read_only=True) as store:
            self.assertEqual(len(store.list_attempts()), 12)
            with self.assertRaises(sqlite3.OperationalError):
                store.conn.execute("CREATE TABLE unwanted (id INTEGER)")
        self.assertEqual(sha(db), original)
        with self.assertRaises(StoreError):
            Store(root / "missing.sqlite3", read_only=True)
        self.assertFalse((root / "missing.sqlite3").exists())
        Path(str(db) + "-wal").write_bytes(b"live")
        with self.assertRaises(StoreError):
            Store(db, read_only=True)

    def test_manifest_anchor_extra_file_and_symlink_rejection(self):
        with self.assertRaisesRegex(ValueError, "retained hash"):
            verify_snapshot(self.source, "f" * 64)
        root = self.copy()
        (root / "untracked.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "file set"):
            verify_snapshot(root, self.anchor)
        (root / "untracked.json").unlink()
        (root / "link").symlink_to(root / "results.json")
        with self.assertRaisesRegex(ValueError, "Symlink"):
            verify_snapshot(root, self.anchor)

    def test_rehashed_public_input_substitution_is_rejected(self):
        root = self.copy()
        row = read(root / "results.json")["rows"][0]
        path = root / row["artifact_directory"] / "public_input.json"
        world = read(path)
        world["task_id"] = "TASK-substituted"
        write_json(path, world)
        with self.assertRaisesRegex(ValueError, "public input differs"):
            verify_snapshot(root, self.rehash(root))

    def test_rehashed_measurement_and_report_drift_are_rejected(self):
        root = self.copy()
        report = read(root / "results.json")
        path = root / report["rows"][0]["artifact_directory"] / "measurement.json"
        measurement = read(path)
        measurement["timing"]["end_to_end_seconds"] += 1
        write_json(path, measurement)
        with self.assertRaisesRegex(ValueError, "measurement mismatch"):
            verify_snapshot(root, self.rehash(root))

    def test_rehashed_false_acceptance_boolean_is_rejected(self):
        root = self.copy()
        report = read(root / "results.json")
        report["summary"]["formal_gate2_pass"] = True
        write_json(root / "results.json", report)
        write_json(root / "summary.json", report["summary"])
        with self.assertRaisesRegex(ValueError, "Summary differs"):
            verify_snapshot(root, self.rehash(root))

    def test_policy_binding_timestamp_and_null_limits(self):
        for field, value in (("campaign_config_sha256", "0" * 64), ("frozen_at", "2999-01-01T00:00:00Z"),
                             ("min_public_worlds", True), ("max_p95_seconds", float("nan"))):
            with self.subTest(field=field):
                policy = {**self.policy, field: value}
                with self.assertRaises(ValueError):
                    audit_campaign(self.source, manifest_sha256=self.anchor, policy=policy)

    def test_unknown_cost_and_impossible_thresholds_block(self):
        policy = {**self.policy, "max_total_cost_usd": 0, "require_complete_usage": True,
                  "min_public_worlds": 2, "max_p95_seconds": 0}
        result = audit_campaign(self.source, manifest_sha256=self.anchor, policy=policy)
        self.assertFalse(result["machine_checks_passed"])
        self.assertEqual(set(result["failed_checks"]), {"cost", "usage_coverage", "minimum_public_worlds", "latency"})

    def test_diagnostics_never_pass_product_gate(self):
        policy = {**self.policy, "scope": "product", "max_total_cost_usd": 100,
                  "max_p95_seconds": 60, "require_complete_usage": True}
        result = audit_campaign(self.source, manifest_sha256=self.anchor, policy=policy)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("product_campaign", result["failed_checks"])
        self.assertIn("request_receipts_present", result["failed_checks"])
        self.assertFalse(result["commercial_release_approved"])

    def test_cli_writes_separate_report_refuses_overwrite_and_source_output(self):
        root = self.copy().parent
        policy_path, output = root / "policy.json", root / "audit.json"
        write_json(policy_path, self.policy)
        argv = ["--source", str(self.source), "--manifest-sha256", self.anchor,
                "--policy", str(policy_path), "--out", str(output)]
        self.assertEqual(main(argv), 0)
        self.assertFalse(read(output)["commercial_release_approved"])
        self.assertEqual(main(argv), 2)
        argv[-1] = str(self.source / "audit.json")
        self.assertEqual(main(argv), 2)
        self.assertFalse((self.source / "audit.json").exists())


if __name__ == "__main__":
    unittest.main()
