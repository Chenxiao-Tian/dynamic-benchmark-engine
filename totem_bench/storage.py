"""Transactional, immutable persistence for synthetic benchmark verification.

Local SQLite is an evaluator-owned store, not a security sandbox. Candidate
adapters receive only ``get_world``; environment, gold and recipe metadata are
kept in separate tables. The PostgreSQL companion enforces database-role access.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Iterable


class StoreError(ValueError):
    """Invalid content, evidence or an attempted mutation of a frozen object."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS dynamic_component_versions (
 component_id TEXT NOT NULL, version TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)),
 sha256 TEXT NOT NULL CHECK(length(sha256)=64), created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 PRIMARY KEY(component_id,version));
CREATE TABLE IF NOT EXISTS dynamic_recipe_versions (
 recipe_id TEXT NOT NULL, version TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)),
 sha256 TEXT NOT NULL CHECK(length(sha256)=64), created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 PRIMARY KEY(recipe_id,version));
CREATE TABLE IF NOT EXISTS dynamic_instances (
 instance_id TEXT PRIMARY KEY, schema_version TEXT NOT NULL, world TEXT NOT NULL CHECK(json_valid(world)),
 public_sha256 TEXT NOT NULL CHECK(length(public_sha256)=64),
 created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE TABLE IF NOT EXISTS private_dynamic_instance_artifacts (
 instance_id TEXT PRIMARY KEY REFERENCES dynamic_instances(instance_id),
 recipe_id TEXT NOT NULL, recipe_version TEXT NOT NULL, metadata TEXT NOT NULL CHECK(json_valid(metadata)),
 environment TEXT NOT NULL CHECK(json_valid(environment)), gold TEXT NOT NULL CHECK(json_valid(gold)),
 private_sha256 TEXT NOT NULL CHECK(length(private_sha256)=64),
 instance_sha256 TEXT NOT NULL CHECK(length(instance_sha256)=64),
 FOREIGN KEY(recipe_id,recipe_version) REFERENCES dynamic_recipe_versions(recipe_id,version));
CREATE TABLE IF NOT EXISTS dynamic_suite_versions (
 suite_id TEXT NOT NULL, version TEXT NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)),
 sha256 TEXT NOT NULL CHECK(length(sha256)=64), created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 PRIMARY KEY(suite_id,version));
CREATE TABLE IF NOT EXISTS dynamic_suite_members (
 suite_id TEXT NOT NULL, version TEXT NOT NULL, instance_id TEXT NOT NULL REFERENCES dynamic_instances(instance_id),
 ordinal INTEGER NOT NULL CHECK(ordinal>=0),
 PRIMARY KEY(suite_id,version,instance_id), UNIQUE(suite_id,version,ordinal),
 FOREIGN KEY(suite_id,version) REFERENCES dynamic_suite_versions(suite_id,version));
CREATE INDEX IF NOT EXISTS dynamic_suite_members_instance_idx ON dynamic_suite_members(instance_id);
CREATE TABLE IF NOT EXISTS dynamic_runs (
 run_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL REFERENCES dynamic_instances(instance_id),
 adapter_mode TEXT NOT NULL, run_kind TEXT NOT NULL CHECK(run_kind IN ('framework_verification','real_totem')),
 config TEXT NOT NULL CHECK(json_valid(config)), status TEXT NOT NULL CHECK(status IN ('collecting','finished')),
 trace_count INTEGER NOT NULL CHECK(trace_count>=0), payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
 created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE INDEX IF NOT EXISTS dynamic_runs_instance_idx ON dynamic_runs(instance_id);
CREATE TABLE IF NOT EXISTS private_dynamic_trace (
 run_id TEXT NOT NULL REFERENCES dynamic_runs(run_id), seq INTEGER NOT NULL CHECK(seq>=0),
 payload TEXT NOT NULL CHECK(json_valid(payload)), payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
 PRIMARY KEY(run_id,seq), CHECK(json_extract(payload,'$.seq')=seq));
CREATE TABLE IF NOT EXISTS private_dynamic_run_artifacts (
 run_id TEXT PRIMARY KEY REFERENCES dynamic_runs(run_id),
 context TEXT NOT NULL CHECK(json_valid(context)), execution TEXT NOT NULL CHECK(json_valid(execution)));
CREATE TABLE IF NOT EXISTS private_dynamic_scores (
 run_id TEXT NOT NULL REFERENCES dynamic_runs(run_id), evaluator_version TEXT NOT NULL,
 grade TEXT NOT NULL CHECK(json_valid(grade)), grade_sha256 TEXT NOT NULL CHECK(length(grade_sha256)=64),
 created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 PRIMARY KEY(run_id,evaluator_version));

-- A start and its optional terminal outcome are separate immutable records.
-- A killed runner therefore leaves an observable started attempt.
CREATE TABLE IF NOT EXISTS dynamic_attempts (
 attempt_id TEXT PRIMARY KEY CHECK(length(attempt_id)>0),
 instance_id TEXT NOT NULL REFERENCES dynamic_instances(instance_id),
 adapter_mode TEXT NOT NULL CHECK(length(adapter_mode)>0),
 run_kind TEXT NOT NULL CHECK(run_kind IN ('framework_verification','real_totem')),
 config TEXT NOT NULL CHECK(json_valid(config) AND json_type(config)='object'),
 payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
 created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE INDEX IF NOT EXISTS dynamic_attempts_instance_idx ON dynamic_attempts(instance_id);
CREATE TABLE IF NOT EXISTS private_dynamic_attempt_outcomes (
 attempt_id TEXT PRIMARY KEY REFERENCES dynamic_attempts(attempt_id),
 status TEXT NOT NULL CHECK(status IN ('finished','invalid_output','adapter_error','adapter_timeout','runner_error')),
 run_id TEXT UNIQUE REFERENCES dynamic_runs(run_id),
 error TEXT CHECK(error IS NULL OR (json_valid(error) AND json_type(error)='object' AND json(error)!='{}')),
 payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
 finished_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')),
 CHECK((status='finished' AND run_id IS NOT NULL AND error IS NULL)
    OR (status!='finished' AND run_id IS NULL AND error IS NOT NULL)));
CREATE TRIGGER IF NOT EXISTS dynamic_attempt_outcomes_insert_guard BEFORE INSERT ON private_dynamic_attempt_outcomes
WHEN NEW.status='finished'
BEGIN
 SELECT CASE WHEN NOT EXISTS (
   SELECT 1 FROM dynamic_attempts a JOIN dynamic_runs r ON r.run_id=NEW.run_id
   WHERE a.attempt_id=NEW.attempt_id AND r.status='finished'
     AND a.instance_id=r.instance_id AND a.adapter_mode=r.adapter_mode
     AND a.run_kind=r.run_kind AND a.config=r.config)
   THEN RAISE(ABORT,'attempt result does not match its finished run') END;
END;

CREATE TRIGGER IF NOT EXISTS dynamic_runs_insert_guard BEFORE INSERT ON dynamic_runs
BEGIN
 SELECT CASE WHEN NEW.status != 'collecting'
   THEN RAISE(ABORT,'a run must begin collecting') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_trace_insert_guard BEFORE INSERT ON private_dynamic_trace
BEGIN
 SELECT CASE WHEN (SELECT status FROM dynamic_runs WHERE run_id=NEW.run_id) IS NOT 'collecting'
   THEN RAISE(ABORT,'run trace is frozen') END;
 SELECT CASE WHEN NEW.seq != (SELECT count(*) FROM private_dynamic_trace WHERE run_id=NEW.run_id)
   THEN RAISE(ABORT,'trace sequence must be contiguous') END;
 SELECT CASE WHEN NEW.seq >= (SELECT trace_count FROM dynamic_runs WHERE run_id=NEW.run_id)
   THEN RAISE(ABORT,'trace exceeds declared count') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_suite_member_guard BEFORE INSERT ON dynamic_suite_members
BEGIN
 SELECT CASE WHEN NEW.instance_id IS NOT
   (SELECT json_extract(payload,'$.instance_ids[' || NEW.ordinal || ']') FROM dynamic_suite_versions
    WHERE suite_id=NEW.suite_id AND version=NEW.version)
   THEN RAISE(ABORT,'suite membership differs from frozen manifest') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_scores_insert_guard BEFORE INSERT ON private_dynamic_scores
BEGIN
 SELECT CASE WHEN json_extract(NEW.grade,'$.evaluator_version') IS NOT NEW.evaluator_version
   THEN RAISE(ABORT,'evaluator version differs from grade') END;
 SELECT CASE WHEN json_type(NEW.grade,'$.checks') IS NOT 'array'
   OR json_array_length(NEW.grade,'$.checks')=0
   THEN RAISE(ABORT,'grade requires checks') END;
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM private_dynamic_run_artifacts WHERE run_id=NEW.run_id)
   OR (SELECT count(*) FROM private_dynamic_trace WHERE run_id=NEW.run_id) IS NOT
      (SELECT trace_count FROM dynamic_runs WHERE run_id=NEW.run_id)
   THEN RAISE(ABORT,'grade requires complete trace and artifacts') END;
 SELECT CASE WHEN json_type(NEW.grade,'$.context_score') NOT IN ('integer','real')
   OR json_type(NEW.grade,'$.task_score') NOT IN ('integer','real')
   OR json_type(NEW.grade,'$.total_score') NOT IN ('integer','real')
   OR json_extract(NEW.grade,'$.context_score') IS NULL
   OR json_extract(NEW.grade,'$.task_score') IS NULL
   OR json_extract(NEW.grade,'$.total_score') IS NULL
   OR json_extract(NEW.grade,'$.context_score') NOT BETWEEN 0 AND 50
   OR json_extract(NEW.grade,'$.task_score') NOT BETWEEN 0 AND 50
   OR json_extract(NEW.grade,'$.total_score') NOT BETWEEN 0 AND 100
   OR abs(json_extract(NEW.grade,'$.total_score')-json_extract(NEW.grade,'$.context_score')-
          json_extract(NEW.grade,'$.task_score'))>0.001
   THEN RAISE(ABORT,'invalid grade scores') END;
 SELECT CASE WHEN EXISTS(SELECT 1 FROM json_each(NEW.grade,'$.checks') c
   WHERE json_type(c.value,'$.id') IS NOT 'text' OR json_extract(c.value,'$.id')=''
     OR json_extract(c.value,'$.layer') IS NULL OR json_extract(c.value,'$.layer') NOT IN ('context','task')
     OR json_type(c.value,'$.evidence') IS NOT 'object'
     OR json_type(c.value,'$.evidence.source_ids') IS NOT 'array'
     OR json_type(c.value,'$.evidence.trace_seqs') IS NOT 'array'
     OR EXISTS(SELECT 1 FROM json_each(c.value,'$.evidence') e WHERE e.key NOT IN ('source_ids','trace_seqs')))
   OR (SELECT count(DISTINCT json_extract(c.value,'$.id')) FROM json_each(NEW.grade,'$.checks') c)
      !=json_array_length(NEW.grade,'$.checks')
   THEN RAISE(ABORT,'invalid check structure or evidence scope') END;
 SELECT CASE WHEN EXISTS(
   SELECT 1 FROM json_each(NEW.grade,'$.checks') c, json_each(c.value,'$.evidence.source_ids') e
   WHERE e.type!='text' OR NOT EXISTS(
     SELECT 1 FROM dynamic_runs r JOIN dynamic_instances i ON i.instance_id=r.instance_id,
                   json_each(i.world,'$.records') src
     WHERE r.run_id=NEW.run_id AND json_extract(src.value,'$.id')=e.value))
   THEN RAISE(ABORT,'grade source reference is outside this instance') END;
 SELECT CASE WHEN EXISTS(
   SELECT 1 FROM json_each(NEW.grade,'$.checks') c, json_each(c.value,'$.evidence.trace_seqs') e
   WHERE e.type!='integer' OR NOT EXISTS(
     SELECT 1 FROM private_dynamic_trace t WHERE t.run_id=NEW.run_id AND t.seq=e.value))
   THEN RAISE(ABORT,'grade trace reference is outside this run') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_initial_grade_policy_guard BEFORE INSERT ON private_dynamic_scores
WHEN NOT EXISTS(SELECT 1 FROM private_dynamic_scores WHERE run_id=NEW.run_id)
BEGIN
 SELECT CASE WHEN EXISTS(SELECT 1 FROM dynamic_runs r WHERE r.run_id=NEW.run_id AND (
   (json_type(r.config,'$.evaluator_version') IS NOT NULL AND NEW.evaluator_version IS NOT json_extract(r.config,'$.evaluator_version'))
   OR (json_type(r.config,'$.score_profile') IS NOT NULL AND json_extract(NEW.grade,'$.score_profile') IS NOT json_extract(r.config,'$.score_profile'))))
   THEN RAISE(ABORT,'initial grade violates the frozen evaluation policy') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_runs_update_guard BEFORE UPDATE ON dynamic_runs
BEGIN
 SELECT CASE WHEN NOT (OLD.status='collecting' AND NEW.status='finished'
   AND NEW.run_id=OLD.run_id AND NEW.instance_id=OLD.instance_id AND NEW.adapter_mode=OLD.adapter_mode
   AND NEW.run_kind=OLD.run_kind AND NEW.config=OLD.config AND NEW.trace_count=OLD.trace_count
   AND NEW.payload_sha256=OLD.payload_sha256 AND NEW.created_at=OLD.created_at)
   THEN RAISE(ABORT,'run metadata is immutable') END;
 SELECT CASE WHEN (SELECT count(*) FROM private_dynamic_trace WHERE run_id=NEW.run_id)!=NEW.trace_count
   THEN RAISE(ABORT,'trace is incomplete') END;
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM private_dynamic_run_artifacts WHERE run_id=NEW.run_id)
   THEN RAISE(ABORT,'run artifacts missing') END;
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM private_dynamic_scores WHERE run_id=NEW.run_id)
   THEN RAISE(ABORT,'run grade missing') END;
END;
CREATE TRIGGER IF NOT EXISTS dynamic_runs_delete_guard BEFORE DELETE ON dynamic_runs
BEGIN SELECT RAISE(ABORT,'run metadata is immutable'); END;
"""

_FROZEN_TABLES = (
    "dynamic_component_versions", "dynamic_recipe_versions", "dynamic_instances",
    "private_dynamic_instance_artifacts", "dynamic_suite_versions", "dynamic_suite_members",
    "private_dynamic_trace", "private_dynamic_run_artifacts", "private_dynamic_scores",
    "dynamic_attempts", "private_dynamic_attempt_outcomes",
)

ATTEMPT_TERMINAL_STATUSES = frozenset({
    "finished", "invalid_output", "adapter_error", "adapter_timeout", "runner_error",
})


def _binding_guard_sql(table: str) -> str:
    return f"""
    CREATE TRIGGER IF NOT EXISTS {table}_binding_guard BEFORE INSERT ON {table}
    BEGIN
      SELECT CASE WHEN json_type(NEW.config) IS NOT 'object'
        OR (json_type(NEW.config,'$.suite_id') IS NULL) != (json_type(NEW.config,'$.suite_version') IS NULL)
        THEN RAISE(ABORT,'suite_id and suite_version must be supplied together') END;
      SELECT CASE WHEN json_type(NEW.config,'$.suite_id') IS NOT NULL AND (
        json_type(NEW.config,'$.suite_id') IS NOT 'text' OR json_type(NEW.config,'$.suite_version') IS NOT 'text'
        OR length(json_extract(NEW.config,'$.suite_id'))=0 OR length(json_extract(NEW.config,'$.suite_version'))=0
        OR NOT EXISTS(SELECT 1 FROM dynamic_suite_members m WHERE m.suite_id=json_extract(NEW.config,'$.suite_id')
          AND m.version=json_extract(NEW.config,'$.suite_version') AND m.instance_id=NEW.instance_id))
        THEN RAISE(ABORT,'invalid explicit suite execution binding') END;
      SELECT CASE WHEN json_type(NEW.config,'$.run_group_id') IS NOT NULL AND (
        json_type(NEW.config,'$.run_group_id') IS NOT 'text' OR length(json_extract(NEW.config,'$.run_group_id'))=0)
        THEN RAISE(ABORT,'run_group_id must be a non-empty string') END;
    END;
    CREATE TRIGGER IF NOT EXISTS {table}_policy_guard BEFORE INSERT ON {table}
    BEGIN
      SELECT CASE WHEN EXISTS(SELECT 1 FROM dynamic_suite_versions s
        WHERE s.suite_id=json_extract(NEW.config,'$.suite_id') AND s.version=json_extract(NEW.config,'$.suite_version')
        AND json_type(s.payload,'$.evaluation') IS NOT NULL AND (
          json_type(s.payload,'$.evaluation') IS NOT 'object'
          OR json_type(s.payload,'$.evaluation.evaluator_version') IS NOT 'text'
          OR json_type(s.payload,'$.evaluation.score_profile') IS NOT 'text'
          OR json_type(s.payload,'$.evaluation.controller') IS NOT 'text'
          OR length(json_extract(s.payload,'$.evaluation.evaluator_version'))=0
          OR length(json_extract(s.payload,'$.evaluation.score_profile'))=0
          OR length(json_extract(s.payload,'$.evaluation.controller'))=0
          OR json_extract(NEW.config,'$.evaluator_version') IS NOT json_extract(s.payload,'$.evaluation.evaluator_version')
          OR json_extract(NEW.config,'$.score_profile') IS NOT json_extract(s.payload,'$.evaluation.score_profile')
          OR json_extract(NEW.config,'$.controller') IS NOT json_extract(s.payload,'$.evaluation.controller')))
        THEN RAISE(ABORT,'execution config violates the frozen suite evaluation policy') END;
    END;
    """


class Store:
    def __init__(self, path: str | Path = ":memory:", *, read_only: bool = False):
        self.path = str(path)
        if read_only:
            # Only closed, frozen snapshots may use immutable SQLite reads.
            # In particular do not silently ignore a live WAL or create a
            # missing database, migrations, triggers or sidecar files.
            frozen = Path(path).absolute()
            if self.path == ":memory:" or not frozen.is_file() or frozen.is_symlink():
                raise StoreError("Read-only Store requires an existing regular snapshot")
            if any(Path(str(frozen) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                raise StoreError("Close and checkpoint the database before snapshot audit")
            self.conn = sqlite3.connect(frozen.resolve().as_uri() + "?mode=ro&immutable=1",
                                        uri=True, isolation_level=None, timeout=30)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA query_only=ON")
            return
        if self.path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=30000")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        for table in ("dynamic_runs", "dynamic_attempts"):
            self.conn.executescript(_binding_guard_sql(table))
        for table in _FROZEN_TABLES:
            for op in ("UPDATE", "DELETE"):
                self.conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_{op.lower()}_guard "
                                  f"BEFORE {op} ON {table} BEGIN "
                                  "SELECT RAISE(ABORT,'frozen content is immutable'); END")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def close(self):
        self.conn.close()

    @contextmanager
    def _atomic(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            self.conn.rollback()
            raise
        else:
            self.conn.commit()

    def _put_version(self, table: str, key_name: str, key: str, version: str, payload: dict):
        if not isinstance(key, str) or not key or not isinstance(version, str) or not version:
            raise StoreError("versioned objects require non-empty string id and version")
        encoded, checksum = canonical_json(payload), digest(payload)
        row = self.conn.execute(f"SELECT payload FROM {table} WHERE {key_name}=? AND version=?",
                                (key, version)).fetchone()
        if row:
            if row[0] != encoded:
                raise StoreError(f"frozen {key}@{version} already has different content")
            return
        self.conn.execute(f"INSERT INTO {table}({key_name},version,payload,sha256) VALUES(?,?,?,?)",
                          (key, version, encoded, checksum))

    def register_components(self, catalog: Iterable[dict]):
        with self._atomic():
            for component in catalog:
                self._put_version("dynamic_component_versions", "component_id",
                                  component["id"], component["version"], component)

    def put_recipe(self, recipe: dict):
        with self._atomic():
            self._put_version("dynamic_recipe_versions", "recipe_id", recipe["id"], recipe["version"], recipe)
        return recipe["id"]

    @staticmethod
    def _verify_instance(instance: dict):
        required = {"schema_version", "id", "recipe", "seed", "world", "environment", "gold", "manifest"}
        if not isinstance(instance, dict) or not required <= instance.keys():
            raise StoreError("instance is incomplete")
        manifest = instance["manifest"]
        expected = {
            "public_sha256": digest(instance["world"]),
            "private_sha256": digest({"environment": instance["environment"], "gold": instance["gold"]}),
            "instance_sha256": digest({k: v for k, v in instance.items() if k != "manifest"}),
        }
        for key, value in expected.items():
            if manifest.get(key) != value:
                raise StoreError(f"instance integrity mismatch: {key}")
        from .scenarios import validate_instance
        errors = validate_instance(instance)
        if errors:
            raise StoreError("Invalid instance: " + "; ".join(errors))

    def put_instance(self, instance: dict):
        self._verify_instance(instance)
        iid, recipe, mf = instance["id"], instance["recipe"], instance["manifest"]
        metadata = {k: v for k, v in instance.items() if k not in {"world", "environment", "gold"}}
        with self._atomic():
            existing = self.conn.execute("SELECT instance_sha256 FROM private_dynamic_instance_artifacts WHERE instance_id=?", (iid,)).fetchone()
            if existing:
                if existing[0] != mf["instance_sha256"] or self.get_instance(iid) != instance:
                    raise StoreError("instance id already has different frozen content")
                return iid
            self._put_version("dynamic_recipe_versions", "recipe_id", recipe["id"], recipe["version"], recipe)
            self.conn.execute("INSERT INTO dynamic_instances(instance_id,schema_version,world,public_sha256) VALUES(?,?,?,?)",
                              (iid, instance["schema_version"], canonical_json(instance["world"]), mf["public_sha256"]))
            self.conn.execute("INSERT INTO private_dynamic_instance_artifacts VALUES(?,?,?,?,?,?,?,?)",
                              (iid, recipe["id"], recipe["version"], canonical_json(metadata), canonical_json(instance["environment"]),
                               canonical_json(instance["gold"]), mf["private_sha256"], mf["instance_sha256"]))
        return iid

    def get_world(self, instance_id: str) -> dict:
        row = self.conn.execute("SELECT world FROM dynamic_instances WHERE instance_id=?", (instance_id,)).fetchone()
        if row is None:
            raise KeyError(instance_id)
        return json.loads(row[0])

    def get_instance(self, instance_id: str) -> dict:
        row = self.conn.execute("SELECT p.world,a.metadata,a.environment,a.gold FROM dynamic_instances p "
                                "JOIN private_dynamic_instance_artifacts a USING(instance_id) WHERE instance_id=?", (instance_id,)).fetchone()
        if row is None:
            raise KeyError(instance_id)
        obj = json.loads(row["metadata"])
        obj.update(world=json.loads(row["world"]), environment=json.loads(row["environment"]), gold=json.loads(row["gold"]))
        self._verify_instance(obj)
        return obj

    def list_instances(self) -> list[dict]:
        return [self.get_instance(r[0]) for r in self.conn.execute("SELECT instance_id FROM dynamic_instances ORDER BY instance_id")]

    def put_suite(self, suite: dict):
        sid, version, ids = suite["id"], suite["version"], suite["instance_ids"]
        if "evaluation" in suite:
            self._validate_policy(suite["evaluation"])
        if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)):
            raise StoreError("suite requires a non-empty unique instance_ids list")
        with self._atomic():
            self._put_version("dynamic_suite_versions", "suite_id", sid, version, suite)
            for ordinal, iid in enumerate(ids):
                row = self.conn.execute("SELECT ordinal FROM dynamic_suite_members WHERE suite_id=? AND version=? AND instance_id=?",
                                        (sid, version, iid)).fetchone()
                if row is None:
                    self.conn.execute("INSERT INTO dynamic_suite_members VALUES(?,?,?,?)", (sid, version, iid, ordinal))
                elif row[0] != ordinal:
                    raise StoreError("suite ordinal mismatch")
        return sid

    def get_suite(self, suite_id: str, version: str) -> dict:
        row = self.conn.execute("SELECT payload FROM dynamic_suite_versions WHERE suite_id=? AND version=?", (suite_id, version)).fetchone()
        if row is None:
            raise KeyError((suite_id, version))
        return json.loads(row[0])

    @staticmethod
    def _validate_trace(trace: list):
        if not isinstance(trace, list):
            raise StoreError("execution.trace must be a list")
        for seq, event in enumerate(trace):
            if not isinstance(event, dict) or type(event.get("seq")) is not int or event["seq"] != seq:
                raise StoreError("trace sequences must be contiguous integers starting at zero")
            if not isinstance(event.get("payload"), dict):
                raise StoreError("trace payload must be an object")

    @staticmethod
    def _validate_grade(grade: dict, world: dict, trace: list):
        if not isinstance(grade.get("evaluator_version"), str) or not grade["evaluator_version"]:
            raise StoreError("grade requires evaluator_version")
        for key, bound in (("context_score", 50), ("task_score", 50), ("total_score", 100)):
            value = grade.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= bound:
                raise StoreError(f"invalid {key}")
        if abs(grade["total_score"] - grade["context_score"] - grade["task_score"]) > 0.001:
            raise StoreError("score totals are inconsistent")
        checks = grade.get("checks")
        if not isinstance(checks, list) or not checks:
            raise StoreError("grade requires non-empty checks")
        sources = {r["id"] for r in world.get("records", [])}
        seqs = {t["seq"] for t in trace}
        seen = set()
        for check in checks:
            if not isinstance(check, dict) or not isinstance(check.get("id"), str) or not check["id"] or check["id"] in seen:
                raise StoreError("grade check ids must be unique strings")
            seen.add(check["id"])
            if check.get("layer") not in {"context", "task"}:
                raise StoreError("check layer must be context or task")
            evidence = check.get("evidence")
            if not isinstance(evidence, dict) or set(evidence) != {"source_ids", "trace_seqs"}:
                raise StoreError("evidence must contain exactly source_ids and trace_seqs")
            if not isinstance(evidence["source_ids"], list) or not isinstance(evidence["trace_seqs"], list):
                raise StoreError("evidence references must be lists")
            for source_id in evidence["source_ids"]:
                if not isinstance(source_id, str) or source_id not in sources:
                    raise StoreError("grade references a source outside this instance")
            for seq in evidence["trace_seqs"]:
                if type(seq) is not int or seq not in seqs:
                    raise StoreError("grade references a trace event outside this run")

    @staticmethod
    def _validate_policy(policy):
        required = {"evaluator_version", "score_profile", "controller"}
        if not isinstance(policy, dict) or not required <= set(policy) or any(
            not isinstance(policy[key], str) or not policy[key] for key in required
        ):
            raise StoreError("suite evaluation policy requires evaluator_version, score_profile and controller")

    def _validate_execution_binding(self, instance_id: str, config: dict) -> None:
        """A suite label is an execution binding, not an inferred membership."""
        if not isinstance(config, dict):
            raise StoreError("config must be an object")
        for name in ("evaluator_version", "score_profile", "controller"):
            if name in config and (not isinstance(config[name], str) or not config[name]):
                raise StoreError(f"config.{name} must be a non-empty string")
        sid, version = config.get("suite_id"), config.get("suite_version")
        if ("suite_id" in config) != ("suite_version" in config):
            raise StoreError("suite_id and suite_version must be supplied together")
        if "suite_id" in config:
            if not all(isinstance(v, str) and v for v in (sid, version)):
                raise StoreError("suite_id and suite_version must be non-empty strings")
            found = self.conn.execute("SELECT 1 FROM dynamic_suite_members WHERE suite_id=? AND version=? AND instance_id=?",
                                      (sid, version, instance_id)).fetchone()
            if not found:
                raise StoreError("instance is not a member of the explicitly bound suite version")
            suite = self.get_suite(sid, version)
            if "evaluation" in suite:
                self._validate_policy(suite["evaluation"])
                if any(config.get(key) != suite["evaluation"][key] for key in ("evaluator_version", "score_profile", "controller")):
                    raise StoreError("execution config violates the frozen suite evaluation policy")
        if "run_group_id" in config and (not isinstance(config["run_group_id"], str) or not config["run_group_id"]):
            raise StoreError("run_group_id must be a non-empty string")

    @staticmethod
    def _execution_filter(suite_id=None, suite_version=None, run_group_id=None, prefix=""):
        if (suite_id is None) != (suite_version is None):
            raise StoreError("suite_id and suite_version must be supplied together")
        clauses, values = [], []
        for key, value in (("suite_id", suite_id), ("suite_version", suite_version), ("run_group_id", run_group_id)):
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise StoreError(f"{key} must be a non-empty string")
                clauses.append(f"json_extract({prefix}config,'$.{key}')=?")
                values.append(value)
        return (" AND " + " AND ".join(clauses) if clauses else ""), tuple(values)

    def begin_attempt(self, instance_id: str, mode: str, *, run_kind: str = "framework_verification",
                      config: dict | None = None, attempt_id: str | None = None) -> str:
        """Commit an attempt before invoking a product or adapter."""
        if run_kind not in {"framework_verification", "real_totem"}:
            raise StoreError("invalid attempt run_kind")
        if not isinstance(mode, str) or not mode:
            raise StoreError("adapter mode is required")
        config = {} if config is None else config
        self.get_world(instance_id)
        self._validate_execution_binding(instance_id, config)
        attempt_id = "ATT-" + uuid.uuid4().hex if attempt_id is None else attempt_id
        if not isinstance(attempt_id, str) or not attempt_id:
            raise StoreError("attempt_id must be a non-empty string")
        snapshot = {"attempt_id": attempt_id, "instance_id": instance_id, "mode": mode,
                    "run_kind": run_kind, "config": config}
        checksum = digest(snapshot)
        with self._atomic():
            old = self.conn.execute("SELECT payload_sha256 FROM dynamic_attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if old:
                if old[0] != checksum:
                    raise StoreError("attempt id already has different frozen content")
                return attempt_id
            self.conn.execute("INSERT INTO dynamic_attempts(attempt_id,instance_id,adapter_mode,run_kind,config,payload_sha256) VALUES(?,?,?,?,?,?)",
                              (attempt_id, instance_id, mode, run_kind, canonical_json(config), checksum))
        return attempt_id

    def finish_attempt(self, attempt_id: str, status: str, *, run_id: str | None = None, error: dict | None = None) -> str:
        """Append exactly one terminal outcome; no grade is invented on error."""
        if status not in ATTEMPT_TERMINAL_STATUSES:
            raise StoreError("invalid attempt terminal status")
        attempt = self.get_attempt(attempt_id)
        if status == "finished":
            if not isinstance(run_id, str) or not run_id or error is not None:
                raise StoreError("finished attempt requires run_id and no error")
            run = self.get_run(run_id)
            if any(attempt[k] != run[k] for k in ("instance_id", "mode", "run_kind", "config")):
                raise StoreError("attempt result does not match its finished run")
        elif run_id is not None or not isinstance(error, dict) or not error:
            raise StoreError("failed attempt requires a non-empty error object and no run_id")
        payload = {"attempt_id": attempt_id, "status": status, "run_id": run_id, "error": error}
        checksum = digest(payload)
        with self._atomic():
            old = self.conn.execute("SELECT payload_sha256 FROM private_dynamic_attempt_outcomes WHERE attempt_id=?", (attempt_id,)).fetchone()
            if old:
                if old[0] != checksum:
                    raise StoreError("attempt already has a different frozen terminal outcome")
                return attempt_id
            self.conn.execute("INSERT INTO private_dynamic_attempt_outcomes(attempt_id,status,run_id,error,payload_sha256) VALUES(?,?,?,?,?)",
                              (attempt_id, status, run_id, canonical_json(error) if error is not None else None, checksum))
        return attempt_id

    def get_attempt(self, attempt_id: str) -> dict:
        row = self.conn.execute("SELECT a.*,o.status,o.run_id,o.error,o.payload_sha256 AS outcome_sha256,o.finished_at "
                                "FROM dynamic_attempts a LEFT JOIN private_dynamic_attempt_outcomes o USING(attempt_id) WHERE a.attempt_id=?",
                                (attempt_id,)).fetchone()
        if row is None:
            raise KeyError(attempt_id)
        attempt = {"id": row["attempt_id"], "attempt_id": row["attempt_id"], "instance_id": row["instance_id"],
                   "mode": row["adapter_mode"], "run_kind": row["run_kind"], "config": json.loads(row["config"]),
                   "status": row["status"] or "started", "run_id": row["run_id"],
                   "error": json.loads(row["error"]) if row["error"] is not None else None,
                   "created_at": row["created_at"], "finished_at": row["finished_at"],
                   "payload_sha256": row["payload_sha256"], "outcome_sha256": row["outcome_sha256"]}
        header = {k: attempt[k] for k in ("attempt_id", "instance_id", "mode", "run_kind", "config")}
        if digest(header) != attempt["payload_sha256"]:
            raise StoreError("attempt header checksum mismatch")
        if attempt["status"] != "started":
            outcome = {k: attempt[k] for k in ("attempt_id", "status", "run_id", "error")}
            if digest(outcome) != attempt["outcome_sha256"]:
                raise StoreError("attempt outcome checksum mismatch")
        return attempt

    def list_attempts(self, suite_id: str | None = None, suite_version: str | None = None,
                      run_group_id: str | None = None) -> list[dict]:
        clause, params = self._execution_filter(suite_id, suite_version, run_group_id)
        rows = self.conn.execute("SELECT attempt_id FROM dynamic_attempts WHERE 1=1" + clause + " ORDER BY created_at,attempt_id", params)
        return [self.get_attempt(row[0]) for row in rows]

    def commit_run(self, instance_id: str, mode: str, context: dict, execution: dict,
                   grade: dict, config: dict | None = None, run_id: str | None = None,
                   run_kind: str = "framework_verification") -> str:
        if run_kind not in {"framework_verification", "real_totem"}:
            raise StoreError("run_kind must explicitly identify framework_verification or real_totem")
        if not isinstance(mode, str) or not mode:
            raise StoreError("adapter mode is required")
        config = {} if config is None else config
        if not all(isinstance(v, dict) for v in (context, execution, grade, config)):
            raise StoreError("run artifacts and config must be objects")
        self._validate_execution_binding(instance_id, config)
        trace = execution.get("trace")
        self._validate_trace(trace)
        world = self.get_world(instance_id)
        self._validate_grade(grade, world, trace)
        if any(key in config and grade.get(key) != config[key] for key in ("evaluator_version", "score_profile")):
            raise StoreError("initial grade violates the frozen evaluation policy")
        run_id = "RUN-" + uuid.uuid4().hex if run_id is None else run_id
        if not isinstance(run_id, str) or not run_id:
            raise StoreError("run_id must be non-empty")
        snapshot = {"instance_id": instance_id, "mode": mode, "run_kind": run_kind,
                    "context": context, "execution": execution, "grade": grade, "config": config}
        checksum = digest(snapshot)
        execution_body = {k: v for k, v in execution.items() if k != "trace"}
        with self._atomic():
            old = self.conn.execute("SELECT payload_sha256,status FROM dynamic_runs WHERE run_id=?", (run_id,)).fetchone()
            if old:
                if old[0] != checksum or old[1] != "finished":
                    raise StoreError("run id already has different or incomplete content")
                return run_id
            self.conn.execute("INSERT INTO dynamic_runs(run_id,instance_id,adapter_mode,run_kind,config,status,trace_count,payload_sha256) "
                              "VALUES(?,?,?,?,?,'collecting',?,?)",
                              (run_id, instance_id, mode, run_kind, canonical_json(config), len(trace), checksum))
            for event in trace:
                self.conn.execute("INSERT INTO private_dynamic_trace VALUES(?,?,?,?)",
                                  (run_id, event["seq"], canonical_json(event), digest(event)))
            self.conn.execute("INSERT INTO private_dynamic_run_artifacts VALUES(?,?,?)",
                              (run_id, canonical_json(context), canonical_json(execution_body)))
            self.conn.execute("INSERT INTO private_dynamic_scores(run_id,evaluator_version,grade,grade_sha256) VALUES(?,?,?,?)",
                              (run_id, grade["evaluator_version"], canonical_json(grade), digest(grade)))
            self.conn.execute("UPDATE dynamic_runs SET status='finished' WHERE run_id=?", (run_id,))
        return run_id

    def add_grade(self, run_id: str, grade: dict):
        run = self.get_run(run_id)
        self._validate_grade(grade, self.get_world(run["instance_id"]), run["execution"]["trace"])
        ev = grade["evaluator_version"]
        with self._atomic():
            old = self.conn.execute("SELECT grade FROM private_dynamic_scores WHERE run_id=? AND evaluator_version=?", (run_id, ev)).fetchone()
            if old:
                if old[0] != canonical_json(grade):
                    raise StoreError("evaluator version already has a different frozen grade")
                return
            self.conn.execute("INSERT INTO private_dynamic_scores(run_id,evaluator_version,grade,grade_sha256) VALUES(?,?,?,?)",
                              (run_id, ev, canonical_json(grade), digest(grade)))

    def get_run(self, run_id: str, evaluator_version: str | None = None) -> dict:
        row = self.conn.execute("SELECT r.*, a.context,a.execution FROM dynamic_runs r "
                                "JOIN private_dynamic_run_artifacts a USING(run_id) WHERE run_id=? AND status='finished'", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        trace = [json.loads(r[0]) for r in self.conn.execute("SELECT payload FROM private_dynamic_trace WHERE run_id=? ORDER BY seq", (run_id,))]
        grades = [json.loads(r[0]) for r in self.conn.execute("SELECT grade FROM private_dynamic_scores WHERE run_id=? ORDER BY rowid", (run_id,))]
        execution = json.loads(row["execution"])
        execution["trace"] = trace
        context, config = json.loads(row["context"]), json.loads(row["config"])
        snapshot = {"instance_id": row["instance_id"], "mode": row["adapter_mode"], "run_kind": row["run_kind"],
                    "config": config, "context": context, "execution": execution}
        originals = [g for g in grades if digest({**snapshot, "grade": g}) == row["payload_sha256"]]
        if len(originals) != 1:
            raise StoreError("original run checksum must identify exactly one preserved grade")
        original = originals[0]
        if evaluator_version is None:
            selected = original
        else:
            selected = next((g for g in grades if g["evaluator_version"] == evaluator_version), None)
            if selected is None:
                raise StoreError(f"run {run_id} has no grade for evaluator {evaluator_version!r}")
        return {"id": row["run_id"], "run_id": row["run_id"], "instance_id": row["instance_id"],
                "mode": row["adapter_mode"], "run_kind": row["run_kind"], "status": row["status"],
                "config": config, "context": context,
                "execution": execution, "grade": selected, "original_grade": original, "grades": grades,
                "selected_evaluator_version": selected["evaluator_version"],
                "selected_grade_sha256": digest(selected),
                "selected_payload_sha256": digest({**snapshot, "grade": selected}),
                "payload_evaluator_version": original["evaluator_version"],
                "payload_sha256_scope": "original_run_snapshot_including_original_grade",
                "created_at": row["created_at"], "payload_sha256": row["payload_sha256"]}

    def list_runs(self, suite_id: str | None = None, suite_version: str | None = None,
                  evaluator_version: str | None = None, run_group_id: str | None = None) -> list[dict]:
        """List runs explicitly executed for the requested suite/group."""
        sql = "SELECT run_id FROM dynamic_runs WHERE status='finished'"
        clause, params = self._execution_filter(suite_id, suite_version, run_group_id)
        sql += clause
        sql += " ORDER BY created_at,run_id"
        return [self.get_run(row[0], evaluator_version) for row in self.conn.execute(sql, params)]

    def list_instance_history(self, suite_id: str, suite_version: str,
                              evaluator_version: str | None = None) -> list[dict]:
        """All historical runs of a suite's members, irrespective of execution binding."""
        self.get_suite(suite_id, suite_version)
        rows = self.conn.execute("SELECT run_id FROM dynamic_runs WHERE status='finished' AND instance_id IN "
                                 "(SELECT instance_id FROM dynamic_suite_members WHERE suite_id=? AND version=?) "
                                 "ORDER BY created_at,run_id", (suite_id, suite_version))
        return [self.get_run(row[0], evaluator_version) for row in rows]

    def summary(self) -> dict:
        names = {"components": "dynamic_component_versions", "recipes": "dynamic_recipe_versions",
                 "instances": "dynamic_instances", "suites": "dynamic_suite_versions", "runs": "dynamic_runs",
                 "trace_events": "private_dynamic_trace", "grades": "private_dynamic_scores",
                 "attempts": "dynamic_attempts", "attempt_outcomes": "private_dynamic_attempt_outcomes"}
        counts = {name: self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for name, table in names.items()}
        counts["run_kinds"] = {r[0]: r[1] for r in self.conn.execute("SELECT run_kind,count(*) FROM dynamic_runs GROUP BY run_kind")}
        counts["attempt_statuses"] = {r[0]: r[1] for r in self.conn.execute(
            "SELECT coalesce(o.status,'started'),count(*) FROM dynamic_attempts a "
            "LEFT JOIN private_dynamic_attempt_outcomes o USING(attempt_id) GROUP BY coalesce(o.status,'started')")}
        return counts
