"""Export integrity, repeatability, quoting, and transaction-size boundaries."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import unittest

from totem_bench.postgres_export import ExportError, MAX_SQL_BYTES, _dollar_quote, _read_snapshot, _verify_snapshot, export_sql
from totem_bench.storage import Store, canonical_json, digest


class PostgresExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.database = self.root / "fixture.sqlite"
        self.output = self.root / "sql"
        self.store = Store(self.database)
        from totem_bench.generator import compile_recipe, recipes
        recipe = next(r for r in recipes() if r["id"] == "dinner.baseline")
        recipe["id"] = "export-fixture"
        recipe["parameters"]["venue"] = "中文 'quoted' \\ $$ $totem_block_deadbeef$ ; DROP TABLE nothing;"
        self.instance = compile_recipe(recipe)
        self.store.register_components([{"id": "c1", "version": "1", "description": "fixture"}])
        self.store.put_instance(self.instance)
        self.store.put_suite({"id": "s1", "version": "1", "instance_ids": [self.instance["id"]]})

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def commit(self, rid, padding=""):
        context = {"selected": "19:30", "padding": padding}
        execution = {"trace": [{"seq": 0, "actor": "runner", "kind": "final_reply", "tool": None, "payload": {"text": "done"}}],
                     "outcome": "completed", "final_reply": "done"}
        grade = {"context_score": 50, "task_score": 50, "total_score": 100, "evaluator_version": "v1", "checks": [
            {"id": "context", "layer": "context", "passed": True, "weight": 50,
             "evidence": {"source_ids": ["S03"], "trace_seqs": []}},
            {"id": "task", "layer": "task", "passed": True, "weight": 50,
             "evidence": {"source_ids": [], "trace_seqs": [0]}}]}
        return self.store.commit_run(self.instance["id"], "reference", context, execution, grade, run_id=rid)

    def manifest(self):
        return json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))

    def test_export_is_deterministic_and_manifest_checks_every_file(self):
        for i in range(5):
            self.commit(f"RUN-{i}")
        first = export_sql(self.database, self.output, batch_runs=2)
        first_contents = [p.read_bytes() for p in first]
        first_manifest = self.manifest()
        again = export_sql(self.database, self.output, batch_runs=2)
        self.assertEqual(first, again)
        self.assertEqual(first_contents, [p.read_bytes() for p in again])
        self.assertEqual(first_manifest, self.manifest())
        self.assertEqual(4, len(first))
        self.assertEqual([0, 2, 2, 1], [len(f["run_ids"]) for f in first_manifest["files"]])
        for file, path in zip(first_manifest["files"], first):
            content = path.read_bytes()
            self.assertEqual(file["sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(file["bytes"], len(content))
            self.assertLess(len(content), MAX_SQL_BYTES)
            self.assertTrue(content.endswith(b"COMMIT;\n"))
        self.assertEqual(5, first_manifest["source_counts"]["totem_benchmark.dynamic_runs"])

    def test_import_orders_dependencies_and_checks_before_insert(self):
        self.commit("RUN-order")
        paths = export_sql(self.database, self.output)
        catalog = paths[0].read_text(encoding="utf-8")
        self.assertLess(catalog.index("dynamic_component_versions"), catalog.index("dynamic_recipe_versions"))
        self.assertLess(catalog.index("dynamic_instances"), catalog.index("dynamic_instance_artifacts"))
        run_sql = paths[1].read_text(encoding="utf-8")
        self.assertLess(run_sql.index("dynamic_runs"), run_sql.index("dynamic_trace"))
        self.assertLess(run_sql.index("dynamic_trace"), run_sql.index("dynamic_run_artifacts"))
        self.assertLess(run_sql.index("dynamic_run_artifacts"), run_sql.index("dynamic_scores"))
        self.assertLess(run_sql.index("dynamic_scores"), run_sql.index("SET status='finished'"))
        self.assertIn('"status":"collecting"', run_sql)
        self.assertIn("existing->>'status' NOT IN ('collecting','finished')", run_sql)
        self.assertNotIn("ON CONFLICT", run_sql)
        self.assertLess(run_sql.index("IF FOUND THEN"), run_sql.index("INSERT INTO"))
        self.assertIn("RAISE EXCEPTION 'immutable import conflict:", run_sql)
        self.assertIn("WHERE run_id=(v#>>'{}') AND status='collecting'", run_sql)

    def test_nested_dollar_quotes_preserve_arbitrary_payload(self):
        self.commit("RUN-quotes")
        paths = export_sql(self.database, self.output)
        sql = paths[0].read_text(encoding="utf-8")
        block_marker = re.search(r"DO (\$totem_block_[0-9a-f]+\$)", sql).group(1)
        self.assertEqual(2, sql.count(block_marker))
        literals = re.findall(r"(\$totem_data_[0-9a-f]+\$)(.*?)\1::jsonb", sql, flags=re.S)
        decoded = [json.loads(body) for _, body in literals]
        public_rows = next(rows for rows in decoded if rows and "world" in rows[0])
        self.assertEqual(self.instance["world"], public_rows[0]["world"])
        text = "$$'; --\\ \n$totem_test_deadbeef$ 中文"
        quoted = _dollar_quote(text, "test")
        delimiter = re.match(r"\$[^$]+\$", quoted).group(0)
        self.assertEqual(text, quoted[len(delimiter):-len(delimiter)])
        self.assertEqual(2, quoted.count(delimiter))

    def test_source_checksum_corruption_is_rejected_before_output(self):
        self.store.conn.execute("INSERT INTO dynamic_component_versions(component_id,version,payload,sha256) VALUES(?,?,?,?)",
                                ("bad", "1", canonical_json({"id": "bad", "version": "1"}), "0" * 64))
        with self.assertRaisesRegex(ExportError, "checksum mismatch"):
            export_sql(self.database, self.output)
        self.assertFalse(self.output.exists())

    def test_incomplete_source_run_is_rejected(self):
        self.store.conn.execute("INSERT INTO dynamic_runs(run_id,instance_id,adapter_mode,run_kind,config,status,trace_count,payload_sha256) "
                                "VALUES('RUN-open',?,'reference','framework_verification','{}','collecting',0,?)", (self.instance["id"], "0" * 64))
        with self.assertRaisesRegex(ExportError, "incomplete run"):
            export_sql(self.database, self.output)
        self.assertFalse(self.output.exists())

    def test_large_batches_split_at_complete_run_boundaries(self):
        for i in range(3):
            self.commit(f"RUN-large-{i}", padding="x" * 650_000)
        paths = export_sql(self.database, self.output)
        self.assertEqual(3, len(paths))
        self.assertTrue(all(path.stat().st_size < MAX_SQL_BYTES for path in paths))
        self.assertEqual([1, 2], [len(f["run_ids"]) for f in self.manifest()["files"][1:]])

    def test_oversized_single_run_fails_without_partial_files(self):
        self.commit("RUN-too-large", padding="x" * MAX_SQL_BYTES)
        with self.assertRaisesRegex(ExportError, "single run exceeds"):
            export_sql(self.database, self.output)
        self.assertFalse(self.output.exists())

    def test_regrade_preserves_original_checksum_and_both_versions(self):
        rid = self.commit("RUN-regrade")
        grade = self.store.get_run(rid)["grade"]
        grade["evaluator_version"] = "v2"
        self.store.add_grade(rid, grade)
        export_sql(self.database, self.output)
        self.assertEqual(2, self.manifest()["source_counts"]["totem_benchmark_private.dynamic_scores"])

    def test_reexport_removes_only_obsolete_manifest_owned_batches(self):
        for i in range(3):
            self.commit(f"RUN-clean-{i}")
        export_sql(self.database, self.output, batch_runs=1)
        unrelated = self.output / "notes.sql"
        unrelated.write_text("-- keep me", encoding="utf-8")
        paths = export_sql(self.database, self.output, batch_runs=3)
        self.assertEqual(2, len(paths))
        self.assertFalse((self.output / "003_runs.sql").exists())
        self.assertTrue(unrelated.exists())

    def test_attempt_export_preserves_success_failure_and_unfinished_denominator(self):
        success = self.store.begin_attempt(self.instance["id"], "reference", attempt_id="ATT-success")
        rid = self.commit("RUN-for-attempt")
        self.store.finish_attempt(success, "finished", run_id=rid)
        failure = self.store.begin_attempt(self.instance["id"], "external_adapter", run_kind="real_totem", attempt_id="ATT-failure")
        self.store.finish_attempt(failure, "adapter_timeout", error={"type": "TimeoutExpired", "message": "timeout"})
        self.store.begin_attempt(self.instance["id"], "external_adapter", run_kind="real_totem", attempt_id="ATT-started")
        paths = export_sql(self.database, self.output, batch_runs=2)
        manifest = self.manifest()
        self.assertEqual(3, manifest["source_counts"]["totem_benchmark.dynamic_attempts"])
        self.assertEqual(2, manifest["source_counts"]["totem_benchmark_private.dynamic_attempt_outcomes"])
        self.assertEqual(1, manifest["source_counts"]["totem_benchmark.dynamic_runs"])
        attempts = [entry for entry in manifest["files"] if entry["attempt_ids"]]
        self.assertEqual(2, len(attempts))
        self.assertEqual({"ATT-success", "ATT-failure", "ATT-started"},
                         {aid for entry in attempts for aid in entry["attempt_ids"]})
        self.assertTrue(all(entry["run_ids"] == [] for entry in attempts))
        sql = "\n".join(p.read_text() for p in paths)
        self.assertIn('"status":"adapter_timeout"', sql)
        self.assertIn('"run_id":null', sql)
        self.assertLess(sql.index("SET status='finished'"), sql.index("totem_benchmark.dynamic_attempts"))
        self.assertLess(sql.index("totem_benchmark.dynamic_attempts"), sql.index("totem_benchmark_private.dynamic_attempt_outcomes"))
        # PostgreSQL normalizes timestamptz JSON from Z to +00:00. Import
        # identity excludes timestamp formatting as it already does created_at.
        self.assertIn("to_jsonb(t)-'created_at'-'finished_at'", sql)
        self.assertIn("existing IS DISTINCT FROM (v-'created_at'-'finished_at')", sql)

    def test_attempt_checksum_failure_is_rejected_before_creating_output(self):
        self.store.conn.execute("INSERT INTO dynamic_attempts(attempt_id,instance_id,adapter_mode,run_kind,config,payload_sha256) "
                                "VALUES('ATT-corrupt',?,'external_adapter','real_totem','{}',?)", (self.instance["id"], "0" * 64))
        with self.assertRaisesRegex(ExportError, "checksum mismatch"):
            export_sql(self.database, self.output)
        self.assertFalse(self.output.exists())

    def test_v1_read_only_export_does_not_require_or_fabricate_attempts(self):
        legacy = Path(__file__).parent / "fixtures/storage_v1.sqlite3"
        before = hashlib.sha256(legacy.read_bytes()).hexdigest()
        export_sql(legacy, self.output)
        self.assertEqual(before, hashlib.sha256(legacy.read_bytes()).hexdigest())
        self.assertEqual(0, self.manifest()["source_counts"]["totem_benchmark.dynamic_attempts"])
        self.assertEqual(1, self.manifest()["source_counts"]["totem_benchmark.dynamic_runs"])
        self.assertEqual(2, self.manifest()["source_counts"]["totem_benchmark_private.dynamic_scores"])

    def test_reexport_removes_only_obsolete_attempt_batches(self):
        for n in range(3):
            self.store.begin_attempt(self.instance["id"], "external_adapter", attempt_id=f"ATT-{n}")
        export_sql(self.database, self.output, batch_runs=1)
        unrelated = self.output / "notes.sql"
        unrelated.write_text("-- keep me")
        export_sql(self.database, self.output, batch_runs=3)
        self.assertFalse((self.output / "003_attempts.sql").exists())
        self.assertTrue(unrelated.exists())

    def test_original_grade_import_precedes_lexically_earlier_regrade(self):
        rid = self.commit("RUN-source")
        source = self.store.get_run(rid)
        grade = {**source["grade"], "evaluator_version": "v2", "score_profile": "profile-2"}
        rid = self.store.commit_run(self.instance["id"], "reference", source["context"], source["execution"], grade,
                                   config={"evaluator_version": "v2", "score_profile": "profile-2"}, run_id="RUN-policy")
        self.store.add_grade(rid, {**grade, "evaluator_version": "v1", "score_profile": "profile-1"})
        paths = export_sql(self.database, self.output)
        sql = "\n".join(p.read_text() for p in paths)
        literals = re.findall(r"(\$totem_data_[0-9a-f]+\$)(.*?)\1::jsonb", sql, flags=re.S)
        arrays = [json.loads(body) for _,body in literals]
        scores = next(rows for rows in arrays if rows and 'grade' in rows[0])
        self.assertEqual(['v2','v1'], [r['evaluator_version'] for r in scores if r['run_id']==rid])

    def test_read_only_snapshot_verification_rejects_initial_grade_policy_mismatch(self):
        rid = self.commit("RUN-policy-integrity")
        snapshot = _read_snapshot(self.database)
        row = next(r for r in snapshot['dynamic_runs'] if r['run_id']==rid)
        row['config'] = {'evaluator_version':'expected','score_profile':'profile-1'}
        artifacts = next(r for r in snapshot['private_dynamic_run_artifacts'] if r['run_id']==rid)
        score = next(r for r in snapshot['private_dynamic_scores'] if r['run_id']==rid)
        trace = [r['payload'] for r in snapshot['private_dynamic_trace'] if r['run_id']==rid]
        row['payload_sha256'] = digest({'instance_id':row['instance_id'],'mode':row['adapter_mode'],'run_kind':row['run_kind'],
                                       'config':row['config'],'context':artifacts['context'],
                                       'execution':{**artifacts['execution'],'trace':trace},'grade':score['grade']})
        with self.assertRaisesRegex(ExportError, 'initial grade'):
            _verify_snapshot(snapshot)


if __name__ == "__main__":
    unittest.main()
