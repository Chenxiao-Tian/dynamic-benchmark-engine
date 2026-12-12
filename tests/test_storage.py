"""Persistence boundary tests; fixtures do not depend on the generator/grader."""
from copy import deepcopy
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from totem_bench.storage import Store, StoreError, canonical_json, digest


def fixture_instance(iid="TDI-storage-1"):
    from totem_bench.generator import compile_recipe, recipes
    recipe = next(r for r in recipes() if r["id"] == "dinner.baseline")
    return compile_recipe(recipe, seed=0 if iid == "TDI-storage-1" else 1)


def fixture_run():
    context = {"candidate_times": ["19:30"], "evidence": {"candidate_times": ["S03"]}}
    execution = {
        "outcome": "completed", "trace": [
            {"seq": 0, "actor": "agent", "kind": "tool_call", "tool": "query_availability",
             "payload": {"candidate_times": ["19:30"]}},
            {"seq": 1, "actor": "tool", "kind": "tool_result", "tool": "query_availability",
             "payload": {"19:30": True}},
        ],
        "final_state": {"reservation": {"start": "19:30"}},
        "final_reply": "已完成", "context_updates": [],
    }
    grade = {
        "context_score": 50, "task_score": 50, "total_score": 100,
        "context_pass": True, "task_pass": True, "business_outcome": "completed",
        "critical_failures": [], "evaluator_version": "storage-1.0",
        "checks": [
            {"id": "source", "layer": "context", "passed": True, "weight": 50,
             "evidence": {"source_ids": ["S03"], "trace_seqs": []}},
            {"id": "receipt", "layer": "task", "passed": True, "weight": 50,
             "evidence": {"source_ids": [], "trace_seqs": [1]}},
        ],
    }
    return context, execution, grade


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "benchmark.sqlite"
        self.store = Store(self.path)
        self.instance = fixture_instance()
        self.store.put_instance(self.instance)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def commit(self, **kwargs):
        return self.store.commit_run(self.instance["id"], "reference", *fixture_run(), **kwargs)

    def raw_run(self, rid, trace_count=1, status="collecting"):
        self.store.conn.execute(
            "INSERT INTO dynamic_runs(run_id,instance_id,adapter_mode,run_kind,config,status,trace_count,payload_sha256) "
            "VALUES(?,?,?,'framework_verification','{}',?,?,?)",
            (rid, self.instance["id"], "reference", status, trace_count, "a" * 64))

    def test_instance_roundtrip_and_public_world_separation(self):
        self.assertEqual(self.instance, self.store.get_instance(self.instance["id"]))
        world = self.store.get_world(self.instance["id"])
        self.assertEqual(self.instance["world"], world)
        self.assertNotIn("evaluator-only", canonical_json(world))
        self.assertNotIn("gold", world)
        world["records"][0]["payload"]["text"] = "mutated copy"
        self.assertEqual(self.instance["world"], self.store.get_world(self.instance["id"]))
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.instance, self.store.get_instance(self.instance["id"]))

    def test_instance_idempotence_and_integrity(self):
        self.store.put_instance(deepcopy(self.instance))
        self.assertEqual(1, self.store.summary()["instances"])
        corrupt = deepcopy(self.instance)
        corrupt["world"]["request"] = "changed without matching hashes"
        with self.assertRaisesRegex(StoreError, "integrity"):
            self.store.put_instance(corrupt)
        corrupt["manifest"]["public_sha256"] = digest(corrupt["world"])
        corrupt["manifest"]["instance_sha256"] = digest({k: v for k, v in corrupt.items() if k != "manifest"})
        with self.assertRaisesRegex(StoreError, "frozen content|Invalid instance"):
            self.store.put_instance(corrupt)

    def test_component_batch_rolls_back_version_collision(self):
        existing = {"id": "baseline", "version": "1", "description": "fixed"}
        self.store.register_components([existing])
        self.store.register_components([deepcopy(existing)])
        with self.assertRaisesRegex(StoreError, "different content"):
            self.store.register_components([
                {"id": "new", "version": "1"}, {**existing, "description": "tampered"}])
        self.assertEqual(1, self.store.summary()["components"])

    def test_suite_is_atomic_and_manifest_controls_membership(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put_suite({"id": "bad", "version": "1", "instance_ids": [self.instance["id"], "missing"]})
        self.assertEqual(0, self.store.summary()["suites"])
        suite = {"id": "good", "version": "1", "instance_ids": [self.instance["id"]]}
        self.store.put_suite(suite)
        self.store.put_suite(deepcopy(suite))
        second = fixture_instance("TDI-storage-2")
        self.store.put_instance(second)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "manifest"):
            self.store.conn.execute("INSERT INTO dynamic_suite_members VALUES('good','1',?,1)", (second["id"],))
        self.assertEqual(suite, self.store.get_suite("good", "1"))

    def test_commit_is_idempotent_and_restores_frozen_trace(self):
        rid = self.commit(run_id="RUN-one")
        run = self.store.get_run(rid)
        context, execution, grade = fixture_run()
        self.assertEqual((context, execution, grade), (run["context"], run["execution"], run["grade"]))
        self.assertEqual("framework_verification", run["run_kind"])
        self.assertEqual(rid, self.commit(run_id=rid))
        with self.assertRaisesRegex(StoreError, "different"):
            self.commit(run_id=rid, config={"changed": True})
        self.assertEqual(1, self.store.summary()["runs"])
        self.assertEqual(2, self.store.summary()["trace_events"])

    def test_commit_rolls_back_after_downstream_database_rejection(self):
        self.store.conn.execute("CREATE TEMP TRIGGER reject_grade BEFORE INSERT ON private_dynamic_scores "
                                "BEGIN SELECT RAISE(ABORT,'injected downstream rejection'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "downstream"):
            self.commit(run_id="RUN-rejected")
        for key in ("runs", "trace_events", "grades"):
            self.assertEqual(0, self.store.summary()[key])
        self.assertEqual(0, self.store.conn.execute("SELECT count(*) FROM private_dynamic_run_artifacts").fetchone()[0])

    def test_invalid_source_or_trace_evidence_never_commits(self):
        for field, bad_value in (("source_ids", ["foreign-instance-source"]), ("trace_seqs", [99]),
                                 ("trace_seqs", [True])):
            context, execution, grade = fixture_run()
            grade["checks"][0]["evidence"][field] = bad_value
            with self.subTest(field=field, value=bad_value), self.assertRaises(StoreError):
                self.store.commit_run(self.instance["id"], "reference", context, execution, grade)
        self.assertEqual(0, self.store.summary()["runs"])

    def test_direct_sql_enforces_same_run_evidence(self):
        rid = self.commit(run_id="RUN-valid")
        for field, values in (("source_ids", ["not-in-this-instance"]), ("trace_seqs", [100])):
            grade = fixture_run()[2]
            grade["evaluator_version"] = "invalid-" + field
            grade["checks"][0]["evidence"][field] = values
            with self.subTest(field=field), self.assertRaises(sqlite3.IntegrityError):
                self.store.conn.execute("INSERT INTO private_dynamic_scores(run_id,evaluator_version,grade,grade_sha256) "
                                        "VALUES(?,?,?,?)", (rid, grade["evaluator_version"], canonical_json(grade), digest(grade)))
        self.assertEqual(1, self.store.summary()["grades"])

    def test_new_runs_cannot_skip_collection(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "begin collecting"):
            self.raw_run("RUN-shortcut", status="finished")
        self.assertEqual(0, self.store.summary()["runs"])

    def test_incomplete_run_cannot_finish_and_trace_cannot_have_gaps(self):
        self.raw_run("RUN-incomplete", trace_count=1)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "trace is incomplete"):
            self.store.conn.execute("UPDATE dynamic_runs SET status='finished' WHERE run_id='RUN-incomplete'")
        event = fixture_run()[1]["trace"][1]
        with self.assertRaisesRegex(sqlite3.IntegrityError, "contiguous"):
            self.store.conn.execute("INSERT INTO private_dynamic_trace VALUES(?,?,?,?)",
                                    ("RUN-incomplete", 1, canonical_json(event), digest(event)))
        with self.assertRaises(KeyError):
            self.store.get_run("RUN-incomplete")

    def test_finished_run_and_immutable_data_reject_raw_mutations(self):
        rid = self.commit(run_id="RUN-frozen")
        event = {"seq": 2, "payload": {}}
        with self.assertRaisesRegex(sqlite3.IntegrityError, "frozen"):
            self.store.conn.execute("INSERT INTO private_dynamic_trace VALUES(?,?,?,?)",
                                    (rid, 2, canonical_json(event), digest(event)))
        statements = [
            "DELETE FROM private_dynamic_trace", "UPDATE private_dynamic_trace SET payload='{}'",
            "DELETE FROM private_dynamic_scores", "UPDATE dynamic_instances SET world='{}'",
            "UPDATE dynamic_runs SET status='collecting'", "DELETE FROM dynamic_runs",
        ]
        for statement in statements:
            with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                self.store.conn.execute(statement)
        self.assertEqual(2, len(self.store.get_run(rid)["execution"]["trace"]))

    def test_regrading_adds_version_without_changing_original(self):
        rid = self.commit(run_id="RUN-regrade")
        grade = fixture_run()[2]
        original_hash = self.store.get_run(rid)["payload_sha256"]
        grade["evaluator_version"] = "storage-2.0"
        self.store.add_grade(rid, grade)
        self.store.add_grade(rid, deepcopy(grade))
        grade["checks"][0]["passed"] = False
        with self.assertRaisesRegex(StoreError, "different frozen grade"):
            self.store.add_grade(rid, grade)
        run = self.store.get_run(rid)
        self.assertEqual(2, len(run["grades"]))
        self.assertEqual("storage-1.0", run["grades"][0]["evaluator_version"])
        self.assertEqual(original_hash, run["payload_sha256"])

    def test_run_kind_and_suite_filters_are_explicit(self):
        self.store.put_suite({"id": "s", "version": "1", "instance_ids": [self.instance["id"]]})
        binding = {"suite_id": "s", "suite_version": "1"}
        self.commit(run_id="RUN-verification", config=binding)
        self.commit(run_id="RUN-real", run_kind="real_totem", config=binding)
        self.assertEqual(2, len(self.store.list_runs("s", "1")))
        with self.assertRaises(StoreError):
            self.store.list_runs("s")
        with self.assertRaises(StoreError):
            self.commit(run_kind="production-ish")
        self.assertEqual({"framework_verification": 1, "real_totem": 1}, self.store.summary()["run_kinds"])

    def test_attempt_start_survives_reopen_and_failures_are_preserved(self):
        aid = self.store.begin_attempt(self.instance["id"], "external_adapter", run_kind="real_totem")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual("started", self.store.get_attempt(aid)["status"])
        for status in ("invalid_output", "adapter_error", "adapter_timeout", "runner_error"):
            current = aid if status == "invalid_output" else self.store.begin_attempt(self.instance["id"], "external_adapter", run_kind="real_totem")
            self.store.finish_attempt(current, status, error={"type": status, "message": "observed failure"})
        attempts = self.store.list_attempts()
        self.assertEqual(4, len(attempts))
        self.assertTrue(all(a["error"] and a["run_id"] is None for a in attempts))
        self.assertEqual(0, self.store.summary()["runs"])
        self.assertEqual(0, self.store.summary()["grades"])
        self.assertEqual(4, sum(self.store.summary()["attempt_statuses"].values()))

    def test_attempt_success_is_linked_once_and_terminal_outcome_is_immutable(self):
        config = {"run_group_id": "campaign-1"}
        aid = self.store.begin_attempt(self.instance["id"], "reference", config=config, attempt_id="ATT-one")
        self.assertEqual(aid, self.store.begin_attempt(self.instance["id"], "reference", config=config, attempt_id=aid))
        rid = self.commit(run_id="RUN-attempt", config=config)
        self.store.finish_attempt(aid, "finished", run_id=rid)
        self.store.finish_attempt(aid, "finished", run_id=rid)
        self.assertEqual(rid, self.store.get_attempt(aid)["run_id"])
        with self.assertRaises(StoreError):
            self.store.finish_attempt(aid, "adapter_error", error={"message": "rewrite"})
        for table in ("dynamic_attempts", "private_dynamic_attempt_outcomes"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.conn.execute(f"DELETE FROM {table}")
        second = self.store.begin_attempt(self.instance["id"], "reference", config=config)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.finish_attempt(second, "finished", run_id=rid)

    def test_attempt_cannot_link_a_different_execution_or_manufacture_failure_grade(self):
        aid = self.store.begin_attempt(self.instance["id"], "external_adapter", run_kind="real_totem")
        rid = self.commit()
        with self.assertRaisesRegex(StoreError, "does not match"):
            self.store.finish_attempt(aid, "finished", run_id=rid)
        with self.assertRaises(StoreError):
            self.store.finish_attempt(aid, "adapter_timeout", run_id=rid, error={"message": "timeout"})
        with self.assertRaises(StoreError):
            self.store.finish_attempt(aid, "invalid_output", error={})
        self.assertEqual("started", self.store.get_attempt(aid)["status"])
        with self.assertRaisesRegex(sqlite3.IntegrityError, "does not match"):
            self.store.conn.execute("INSERT INTO private_dynamic_attempt_outcomes(attempt_id,status,run_id,payload_sha256) VALUES(?,'finished',?,?)",
                                    (aid, rid, "a" * 64))

    def test_suite_execution_filters_do_not_mix_member_history(self):
        for version in ("A", "B"):
            self.store.put_suite({"id": "shared", "version": version, "instance_ids": [self.instance["id"]]})
            config = {"suite_id": "shared", "suite_version": version, "run_group_id": "group-" + version}
            aid = self.store.begin_attempt(self.instance["id"], "reference", config=config)
            rid = self.commit(run_id="RUN-" + version, config=config)
            self.store.finish_attempt(aid, "finished", run_id=rid)
        self.commit(run_id="RUN-unbound")
        self.assertEqual(["RUN-A"], [r["id"] for r in self.store.list_runs("shared", "A")])
        self.assertEqual(["RUN-B"], [r["id"] for r in self.store.list_runs(run_group_id="group-B")])
        self.assertEqual(1, len(self.store.list_attempts("shared", "A")))
        self.assertEqual(1, len(self.store.list_attempts(run_group_id="group-B")))
        self.assertEqual(3, len(self.store.list_instance_history("shared", "A")))

    def test_invalid_suite_binding_is_rejected_before_persistence(self):
        for config in ({"suite_id": "s"}, {"suite_id": "s", "suite_version": "missing"},
                       {"suite_id": None, "suite_version": None}, {"run_group_id": ""}):
            with self.subTest(config=config), self.assertRaises(StoreError):
                self.commit(config=config)
            with self.subTest(config=config), self.assertRaises(StoreError):
                self.store.begin_attempt(self.instance["id"], "reference", config=config)
        self.assertEqual(0, self.store.summary()["attempts"])
        self.assertEqual(0, self.store.summary()["runs"])

    def test_regrade_selection_is_explicit_and_hash_scopes_are_reproducible(self):
        rid = self.commit()
        original = self.store.get_run(rid)
        revised = deepcopy(original["grade"])
        revised.update(evaluator_version="storage-2.0", context_score=45, total_score=95)
        self.store.add_grade(rid, revised)
        default = self.store.get_run(rid)
        self.assertEqual(original["grade"], default["grade"])
        self.assertEqual(default["payload_sha256"], default["selected_payload_sha256"])
        selected = self.store.get_run(rid, evaluator_version="storage-2.0")
        self.assertEqual(revised, selected["grade"])
        self.assertEqual(original["grade"], selected["original_grade"])
        self.assertEqual(original["payload_sha256"], selected["payload_sha256"])
        snapshot = {k: selected[k] for k in ("instance_id", "mode", "run_kind", "context", "execution", "grade", "config")}
        self.assertEqual(digest(snapshot), selected["selected_payload_sha256"])
        self.assertEqual(digest(revised), selected["selected_grade_sha256"])
        self.assertNotEqual(selected["payload_sha256"], selected["selected_payload_sha256"])
        with self.assertRaisesRegex(StoreError, "no grade"):
            self.store.list_runs(evaluator_version="does-not-exist")

    def test_v1_snapshot_migrates_additively_without_changing_frozen_rows(self):
        fixture = Path(__file__).parent / "fixtures" / "storage_v1.sqlite3"
        migrated = Path(self.temp.name) / "legacy.sqlite3"
        shutil.copyfile(fixture, migrated)
        def old_rows(path):
            with sqlite3.connect(path) as conn:
                names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
                         if r[0] not in {"dynamic_attempts", "private_dynamic_attempt_outcomes"}]
                return {name: conn.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in names}
        before = old_rows(migrated)
        with Store(migrated) as upgraded:
            run = upgraded.get_run("RUN-legacy")
            self.assertEqual("storage-1.0", run["grade"]["evaluator_version"])
            self.assertEqual(2, len(run["grades"]))
            self.assertEqual(0, upgraded.summary()["attempts"])
            self.assertEqual(1, len(upgraded.list_runs("legacy", "1")))
        self.assertEqual(before, old_rows(migrated))

    def test_rehashed_public_hint_cannot_enter_store(self):
        forged = deepcopy(self.instance)
        forged["world"]["inventory_hint"] = {"19:00": False, "19:30": True}
        forged["id"] = "TDI-" + digest({k: v for k, v in forged.items() if k not in {"id", "manifest"}})[:24]
        forged["manifest"]["public_sha256"] = digest(forged["world"])
        forged["manifest"]["instance_sha256"] = digest({k: v for k, v in forged.items() if k != "manifest"})
        with self.assertRaisesRegex(StoreError, "Invalid instance"):
            self.store.put_instance(forged)
        self.assertEqual(1, self.store.summary()["instances"])

    def test_suite_policy_binds_attempt_config_and_initial_grade_but_allows_regrade(self):
        policy = {"evaluator_version": "storage-1.0", "score_profile": "profile-1", "controller": "controller-1"}
        self.store.put_suite({"id": "policy", "version": "1", "instance_ids": [self.instance["id"]], "evaluation": policy})
        config = {**policy, "suite_id": "policy", "suite_version": "1"}
        for key in policy:
            bad = {**config, key: "different"}
            with self.subTest(key=key), self.assertRaisesRegex(StoreError, "evaluation policy"):
                self.store.begin_attempt(self.instance["id"], "reference", config=bad)
            with self.subTest(key=key), self.assertRaisesRegex(StoreError, "evaluation policy"):
                self.commit(config=bad)
        context, execution, grade = fixture_run()
        grade["score_profile"] = "profile-1"
        for key in ("evaluator_version", "score_profile"):
            with self.subTest(key=key), self.assertRaisesRegex(StoreError, "initial grade"):
                self.store.commit_run(self.instance["id"], "reference", context, execution, {**grade, key: "other"}, config=config)
        aid = self.store.begin_attempt(self.instance["id"], "reference", config=config)
        rid = self.store.commit_run(self.instance["id"], "reference", context, execution, grade, config=config)
        self.store.finish_attempt(aid, "finished", run_id=rid)
        self.store.add_grade(rid, {**grade, "evaluator_version": "storage-2.0", "score_profile": "profile-2"})
        self.assertEqual("storage-1.0", self.store.get_run(rid)["grade"]["evaluator_version"])
        self.assertEqual("profile-2", self.store.get_run(rid, "storage-2.0")["grade"]["score_profile"])

    def test_direct_sql_enforces_declared_suite_and_initial_grade_policy(self):
        policy = {"evaluator_version": "storage-1.0", "score_profile": "profile-1", "controller": "controller-1"}
        self.store.put_suite({"id": "policy", "version": "1", "instance_ids": [self.instance["id"]], "evaluation": policy})
        with self.assertRaisesRegex(sqlite3.IntegrityError, "suite evaluation policy"):
            self.store.conn.execute("INSERT INTO dynamic_attempts(attempt_id,instance_id,adapter_mode,run_kind,config,payload_sha256) "
                                    "VALUES('bad-policy',?,'reference','framework_verification',?,?)",
                                    (self.instance["id"], canonical_json({"suite_id": "policy", "suite_version": "1"}), "0" * 64))
        context, execution, grade = fixture_run()
        config = {**policy, "suite_id": "policy", "suite_version": "1"}
        self.store.conn.execute("INSERT INTO dynamic_runs(run_id,instance_id,adapter_mode,run_kind,config,status,trace_count,payload_sha256) "
                                "VALUES('raw-policy',?,'reference','framework_verification',?,'collecting',2,?)",
                                (self.instance["id"], canonical_json(config), "a" * 64))
        for event in execution["trace"]:
            self.store.conn.execute("INSERT INTO private_dynamic_trace VALUES(?,?,?,?)", ("raw-policy",event["seq"],canonical_json(event),digest(event)))
        self.store.conn.execute("INSERT INTO private_dynamic_run_artifacts VALUES(?,?,?)",
                                ("raw-policy",canonical_json(context),canonical_json({k:v for k,v in execution.items() if k!='trace'})))
        wrong = {**grade, "evaluator_version": "wrong", "score_profile": "profile-1"}
        with self.assertRaisesRegex(sqlite3.IntegrityError, "initial grade"):
            self.store.conn.execute("INSERT INTO private_dynamic_scores(run_id,evaluator_version,grade,grade_sha256) VALUES(?,?,?,?)",
                                    ("raw-policy","wrong",canonical_json(wrong),digest(wrong)))

    def test_missing_or_malformed_declared_policy_is_not_silently_ignored(self):
        for policy in (None, {}, {"evaluator_version": "x"}):
            with self.subTest(policy=policy), self.assertRaises(StoreError):
                self.store.put_suite({"id": "bad-policy", "version": "1", "instance_ids": [self.instance["id"]], "evaluation": policy})


if __name__ == "__main__":
    unittest.main()
