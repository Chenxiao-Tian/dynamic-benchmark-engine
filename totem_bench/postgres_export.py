"""Export a verified SQLite snapshot into atomic, repeatable PostgreSQL imports.

No network calls are made. Apply the SQL files in manifest order after installing
sql/dynamic_schema.sql. Private evaluator data is deliberately included.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3

from .storage import Store, StoreError, canonical_json, digest


MAX_SQL_BYTES = 1_800_000  # Each emitted SQL file is strictly smaller.


class ExportError(ValueError):
    """The source snapshot or requested output cannot be imported safely."""


@dataclass(frozen=True)
class _Table:
    local: str
    remote: str
    columns: tuple[str, ...]
    keys: tuple[str, ...]
    json_columns: tuple[str, ...] = ()


def _table(local, remote, columns, keys, json_columns=""):
    return _Table(local, remote, tuple(columns.split()), tuple(keys.split()), tuple(json_columns.split()))


_TABLES = (
    _table("dynamic_component_versions", "totem_benchmark_private.dynamic_component_versions",
           "component_id version payload sha256 created_at", "component_id version", "payload"),
    _table("dynamic_recipe_versions", "totem_benchmark_private.dynamic_recipe_versions",
           "recipe_id version payload sha256 created_at", "recipe_id version", "payload"),
    _table("dynamic_instances", "totem_benchmark.dynamic_instances",
           "instance_id schema_version world public_sha256 created_at", "instance_id", "world"),
    _table("private_dynamic_instance_artifacts", "totem_benchmark_private.dynamic_instance_artifacts",
           "instance_id recipe_id recipe_version metadata environment gold private_sha256 instance_sha256",
           "instance_id", "metadata environment gold"),
    _table("dynamic_suite_versions", "totem_benchmark_private.dynamic_suite_versions",
           "suite_id version payload sha256 created_at", "suite_id version", "payload"),
    _table("dynamic_suite_members", "totem_benchmark_private.dynamic_suite_members",
           "suite_id version instance_id ordinal", "suite_id version instance_id"),
    _table("dynamic_runs", "totem_benchmark.dynamic_runs",
           "run_id instance_id adapter_mode run_kind config status trace_count payload_sha256 created_at",
           "run_id", "config"),
    _table("private_dynamic_trace", "totem_benchmark_private.dynamic_trace",
           "run_id seq payload payload_sha256", "run_id seq", "payload"),
    _table("private_dynamic_run_artifacts", "totem_benchmark_private.dynamic_run_artifacts",
           "run_id context execution", "run_id", "context execution"),
    _table("private_dynamic_scores", "totem_benchmark_private.dynamic_scores",
           "run_id evaluator_version grade grade_sha256 created_at", "run_id evaluator_version", "grade"),
    _table("dynamic_attempts", "totem_benchmark.dynamic_attempts",
           "attempt_id instance_id adapter_mode run_kind config payload_sha256 created_at", "attempt_id", "config"),
    _table("private_dynamic_attempt_outcomes", "totem_benchmark_private.dynamic_attempt_outcomes",
           "attempt_id status run_id error payload_sha256 finished_at", "attempt_id", "error"),
)
_CATALOG = _TABLES[:6]
_RUN_TABLES = _TABLES[6:10]
_ATTEMPT_TABLES = _TABLES[10:]


def _read_snapshot(database_path: str | Path) -> dict[str, list[dict]]:
    path = Path(database_path).resolve()
    if not path.is_file():
        raise ExportError("source database does not exist")
    # A read transaction includes WAL data and gives all tables one snapshot.
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ExportError("source database has foreign-key violations")
        data = {}
        present = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        attempt_tables = {t.local for t in _ATTEMPT_TABLES}
        if present & attempt_tables and not attempt_tables <= present:
            raise ExportError("attempt ledger schema is incomplete")
        for table in _TABLES:
            rows = []
            if table.local in attempt_tables and table.local not in present:
                # A read-only v1 snapshot has no attempt ledger. Never invent it.
                data[table.local] = []
                continue
            order = "suite_id,version,ordinal" if table.local == "dynamic_suite_members" else ",".join(table.keys)
            for row in connection.execute(f"SELECT {','.join(table.columns)} FROM {table.local} ORDER BY {order}"):
                item = dict(row)
                for column in table.json_columns:
                    item[column] = json.loads(item[column]) if item[column] is not None else None
                rows.append(item)
            data[table.local] = rows
        return data
    except (sqlite3.DatabaseError, json.JSONDecodeError) as exc:
        raise ExportError(f"cannot read benchmark snapshot: {exc}") from exc
    finally:
        connection.rollback()
        connection.close()


def _verify_snapshot(data: dict[str, list[dict]]) -> None:
    def expect_hash(payload, expected, label):
        if digest(payload) != expected:
            raise ExportError(f"source checksum mismatch: {label}")

    for name in ("dynamic_component_versions", "dynamic_recipe_versions", "dynamic_suite_versions"):
        for row in data[name]:
            expect_hash(row["payload"], row["sha256"], name)
    worlds = {r["instance_id"]: r for r in data["dynamic_instances"]}
    private = {r["instance_id"]: r for r in data["private_dynamic_instance_artifacts"]}
    if set(worlds) != set(private):
        raise ExportError("every instance requires public world and private artifacts")
    recipes = {(r["recipe_id"], r["version"]): r["payload"] for r in data["dynamic_recipe_versions"]}
    for iid, row in worlds.items():
        expect_hash(row["world"], row["public_sha256"], iid + " public world")
        artifacts = private[iid]
        instance = {**artifacts["metadata"], "world": row["world"],
                    "environment": artifacts["environment"], "gold": artifacts["gold"]}
        try:
            Store._verify_instance(instance)
        except (StoreError, KeyError, TypeError, AttributeError) as exc:
            raise ExportError(f"instance integrity failure: {iid}") from exc
        if (instance["id"] != iid or instance["schema_version"] != row["schema_version"]
                or instance["recipe"] != recipes[(artifacts["recipe_id"], artifacts["recipe_version"])]
                or instance["manifest"]["private_sha256"] != artifacts["private_sha256"]
                or instance["manifest"]["instance_sha256"] != artifacts["instance_sha256"]):
            raise ExportError(f"instance metadata differs from stored columns: {iid}")
    for suite in data["dynamic_suite_versions"]:
        members = [m for m in data["dynamic_suite_members"]
                   if (m["suite_id"], m["version"]) == (suite["suite_id"], suite["version"])]
        if ([m["ordinal"] for m in members] != list(range(len(members)))
                or [m["instance_id"] for m in members] != suite["payload"]["instance_ids"]):
            raise ExportError("suite membership differs from its frozen manifest")
    members = {(m["suite_id"], m["version"], m["instance_id"]) for m in data["dynamic_suite_members"]}
    suite_payloads = {(s["suite_id"], s["version"]): s["payload"] for s in data["dynamic_suite_versions"]}

    def verify_binding(row):
        config = row["config"]
        if not isinstance(config, dict):
            raise ExportError("run or attempt config must be an object")
        sid, version = config.get("suite_id"), config.get("suite_version")
        if ("suite_id" in config) != ("suite_version" in config):
            raise ExportError("incomplete suite execution binding")
        if "suite_id" in config and (not all(isinstance(v, str) and v for v in (sid, version))
                                   or (sid, version, row["instance_id"]) not in members):
            raise ExportError("invalid suite execution binding")
        if "suite_id" in config:
            suite = suite_payloads[(sid, version)]
            if "evaluation" in suite:
                Store._validate_policy(suite["evaluation"])
                if any(config.get(key) != suite["evaluation"][key] for key in ("evaluator_version", "score_profile", "controller")):
                    raise ExportError("execution config violates the frozen suite evaluation policy")
        for key in ("evaluator_version", "score_profile", "controller"):
            if key in config and (not isinstance(config[key], str) or not config[key]):
                raise ExportError(f"invalid config.{key}")
        if "run_group_id" in config and (not isinstance(config["run_group_id"], str) or not config["run_group_id"]):
            raise ExportError("invalid run_group_id")

    artifacts_by_run = {r["run_id"]: r for r in data["private_dynamic_run_artifacts"]}
    for run in data["dynamic_runs"]:
        rid = run["run_id"]
        verify_binding(run)
        if run["status"] != "finished":
            raise ExportError(f"cannot export incomplete run: {rid}")
        artifacts = artifacts_by_run.get(rid)
        if not artifacts or "trace" in artifacts["execution"]:
            raise ExportError(f"invalid run artifacts: {rid}")
        traces = [r for r in data["private_dynamic_trace"] if r["run_id"] == rid]
        trace = [r["payload"] for r in traces]
        if len(trace) != run["trace_count"] or any(t["seq"] != t["payload"].get("seq") for t in traces):
            raise ExportError(f"trace count or sequence mismatch: {rid}")
        Store._validate_trace(trace)
        for t in traces:
            expect_hash(t["payload"], t["payload_sha256"], rid + " trace")
        scores = [r for r in data["private_dynamic_scores"] if r["run_id"] == rid]
        snapshot = {"instance_id": run["instance_id"], "mode": run["adapter_mode"], "run_kind": run["run_kind"],
                    "config": run["config"], "context": artifacts["context"],
                    "execution": {**artifacts["execution"], "trace": trace}}
        # Later evaluator versions are append-only; the original grade still
        # must reproduce the immutable run checksum.
        original_found = False
        for score in scores:
            grade = score["grade"]
            if score["evaluator_version"] != grade["evaluator_version"]:
                raise ExportError("score evaluator version mismatch")
            expect_hash(grade, score["grade_sha256"], rid + " score")
            Store._validate_grade(grade, worlds[run["instance_id"]]["world"], trace)
            is_original = digest({**snapshot, "grade": grade}) == run["payload_sha256"]
            if is_original and any(key in run["config"] and grade.get(key) != run["config"][key]
                                   for key in ("evaluator_version", "score_profile")):
                raise ExportError("initial grade violates the frozen evaluation policy")
            original_found |= is_original
        if not original_found:
            raise ExportError(f"original run checksum cannot be reproduced: {rid}")
    attempts = {r["attempt_id"]: r for r in data["dynamic_attempts"]}
    runs = {r["run_id"]: r for r in data["dynamic_runs"]}
    used_runs = set()
    for aid, row in attempts.items():
        verify_binding(row)
        if row["instance_id"] not in worlds or row["run_kind"] not in {"framework_verification", "real_totem"}:
            raise ExportError(f"invalid attempt provenance: {aid}")
        header = {"attempt_id": aid, "instance_id": row["instance_id"], "mode": row["adapter_mode"],
                  "run_kind": row["run_kind"], "config": row["config"]}
        expect_hash(header, row["payload_sha256"], aid + " attempt")
    from .storage import ATTEMPT_TERMINAL_STATUSES
    for outcome in data["private_dynamic_attempt_outcomes"]:
        aid, status, rid = outcome["attempt_id"], outcome["status"], outcome["run_id"]
        if aid not in attempts or status not in ATTEMPT_TERMINAL_STATUSES:
            raise ExportError("invalid attempt terminal outcome")
        payload = {k: outcome[k] for k in ("attempt_id", "status", "run_id", "error")}
        expect_hash(payload, outcome["payload_sha256"], aid + " outcome")
        if status == "finished":
            run, attempt = runs.get(rid), attempts[aid]
            if (not run or outcome["error"] is not None or rid in used_runs
                    or any(run[k] != attempt[k] for k in ("instance_id", "adapter_mode", "run_kind", "config"))):
                raise ExportError("attempt result does not match its finished run")
            used_runs.add(rid)
        elif rid is not None or not isinstance(outcome["error"], dict) or not outcome["error"]:
            raise ExportError("failed attempt must preserve an error without a scored run")


def _dollar_quote(value: str, label: str) -> str:
    """Quote arbitrary text without depending on backslash/session settings."""
    salt = 0
    while True:
        suffix = hashlib.sha256((str(salt) + value).encode("utf-8")).hexdigest()[:20]
        delimiter = f"$totem_{label}_{suffix}$"
        if delimiter not in value:
            return delimiter + value + delimiter
        salt += 1


def _table_block(table: _Table, rows: list[dict]) -> str:
    if not rows:
        return ""
    encoded = _dollar_quote(canonical_json(rows), "data")
    terms = [f"t.{key} = (v->>'{key}')::integer" if key == "seq" else f"t.{key} = v->>'{key}'"
             for key in table.keys]
    where = " AND ".join(terms)
    key_json = ",".join(f"'{key}',v->'{key}'" for key in table.keys)
    if table.local == "dynamic_runs":
        mismatch = "(existing-'status') IS DISTINCT FROM (v-'created_at'-'status') OR existing->>'status' NOT IN ('collecting','finished')"
    else:
        mismatch = "existing IS DISTINCT FROM (v-'created_at'-'finished_at')"
    columns = ",".join(table.columns)
    selected = ",".join(f"r.{column}" for column in table.columns)
    return f"""
  FOR v IN SELECT value FROM jsonb_array_elements({encoded}::jsonb) LOOP
    SELECT to_jsonb(t)-'created_at'-'finished_at' INTO existing FROM {table.remote} t WHERE {where};
    IF FOUND THEN
      IF {mismatch} THEN
        RAISE EXCEPTION 'immutable import conflict: {table.remote} key %', jsonb_build_object({key_json});
      END IF;
    ELSE
      INSERT INTO {table.remote}({columns})
        SELECT {selected} FROM jsonb_populate_record(NULL::{table.remote}, v) r;
    END IF;
  END LOOP;
"""


def _render_sql(tables: tuple[_Table, ...], data: dict[str, list[dict]], run_ids: list[str] | None = None) -> str:
    body = "DECLARE v jsonb; existing jsonb;\nBEGIN\n"
    for table in tables:
        rows = data[table.local]
        if table.local == "dynamic_runs":
            rows = [{**row, "status": "collecting"} for row in rows]
        elif table.local == "private_dynamic_scores":
            # The first inserted grade must be the original score, even if a
            # later regrade has a lexically earlier version. Database guards
            # check initial policy only; append-only regrades may use a new one.
            originals = set()
            for run in data["dynamic_runs"]:
                artifacts = next(r for r in data["private_dynamic_run_artifacts"] if r["run_id"] == run["run_id"])
                trace = [r["payload"] for r in data["private_dynamic_trace"] if r["run_id"] == run["run_id"]]
                snapshot = {"instance_id": run["instance_id"], "mode": run["adapter_mode"], "run_kind": run["run_kind"],
                            "config": run["config"], "context": artifacts["context"],
                            "execution": {**artifacts["execution"], "trace": trace}}
                for score in rows:
                    if score["run_id"] == run["run_id"] and digest({**snapshot, "grade": score["grade"]}) == run["payload_sha256"]:
                        originals.add((score["run_id"], score["evaluator_version"]))
            rows = sorted(rows, key=lambda r: (r["run_id"], (r["run_id"], r["evaluator_version"]) not in originals, r["evaluator_version"]))
        body += _table_block(table, rows)
    if run_ids:
        ids = _dollar_quote(canonical_json(run_ids), "ids")
        body += f"""
  FOR v IN SELECT value FROM jsonb_array_elements({ids}::jsonb) LOOP
    UPDATE totem_benchmark.dynamic_runs SET status='finished'
      WHERE run_id=(v#>>'{{}}') AND status='collecting';
    IF NOT EXISTS(SELECT 1 FROM totem_benchmark.dynamic_runs WHERE run_id=(v#>>'{{}}') AND status='finished') THEN
      RAISE EXCEPTION 'run did not finish: %', v;
    END IF;
  END LOOP;
"""
    body += "END;\n"
    return ("-- Generated by Totem postgres_export v1. Apply in manifest order.\n"
            "-- Exact existing rows are verified; conflicting content aborts this transaction.\n"
            "BEGIN;\nSET LOCAL search_path = pg_catalog;\nDO " + _dollar_quote(body, "block") + ";\nCOMMIT;\n")


def export_sql(database_path: str | Path, out_dir: str | Path, batch_runs: int = 24) -> list[Path]:
    """Return ordered SQL paths and write manifest.json with hashes and counts.

    Run batches are reduced automatically to stay under MAX_SQL_BYTES. A single
    oversized run or catalog is rejected before writing any output files.
    """
    if type(batch_runs) is not int or batch_runs < 1:
        raise ExportError("batch_runs must be a positive integer")
    data = _read_snapshot(database_path)
    try:
        _verify_snapshot(data)
    except (StoreError, KeyError, TypeError, AttributeError) as exc:
        raise ExportError(f"invalid source snapshot: {exc}") from exc
    packages: list[tuple[str, bytes, dict[str, list[dict]], list[str]]] = []
    catalog = {t.local: data[t.local] for t in _CATALOG}
    catalog_sql = _render_sql(_CATALOG, catalog).encode("utf-8")
    if len(catalog_sql) >= MAX_SQL_BYTES:
        raise ExportError("catalog exceeds the per-file byte limit; export a smaller suite snapshot")
    packages.append(("000_catalog.sql", catalog_sql, catalog, []))

    def add_run_batch(ids):
        selected = set(ids)
        subset = {t.local: [r for r in data[t.local] if r["run_id"] in selected] for t in _RUN_TABLES}
        content = _render_sql(_RUN_TABLES, subset, ids).encode("utf-8")
        if len(content) >= MAX_SQL_BYTES:
            if len(ids) == 1:
                raise ExportError(f"single run exceeds the per-file byte limit: {ids[0]}")
            split = len(ids) // 2
            add_run_batch(ids[:split])
            add_run_batch(ids[split:])
            return
        packages.append((f"{len(packages):03d}_runs.sql", content, subset, ids))

    run_ids = [r["run_id"] for r in data["dynamic_runs"]]
    for start in range(0, len(run_ids), batch_runs):
        add_run_batch(run_ids[start:start + batch_runs])

    def add_attempt_batch(ids):
        selected = set(ids)
        subset = {t.local: [r for r in data[t.local] if r["attempt_id"] in selected] for t in _ATTEMPT_TABLES}
        content = _render_sql(_ATTEMPT_TABLES, subset).encode("utf-8")
        if len(content) >= MAX_SQL_BYTES:
            if len(ids) == 1:
                raise ExportError(f"single attempt exceeds the per-file byte limit: {ids[0]}")
            split = len(ids) // 2
            add_attempt_batch(ids[:split])
            add_attempt_batch(ids[split:])
            return
        packages.append((f"{len(packages):03d}_attempts.sql", content, subset, []))

    attempt_ids = [r["attempt_id"] for r in data["dynamic_attempts"]]
    for start in range(0, len(attempt_ids), batch_runs):
        add_attempt_batch(attempt_ids[start:start + batch_runs])
    manifest = {
        "format": "totem-postgres-import-v1", "contains_private_evaluator_data": True,
        "required_schema_revision": "1.1", "includes_attempt_ledger": True,
        "source_snapshot_sha256": digest(data), "maximum_sql_bytes_exclusive": MAX_SQL_BYTES,
        "requested_batch_runs": batch_runs,
        "source_counts": {t.remote: len(data[t.local]) for t in _TABLES},
        "files": [{"path": name, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                   "row_counts": {next(t.remote for t in _TABLES if t.local == local): len(rows)
                                  for local, rows in subset.items()}, "run_ids": ids,
                   "attempt_ids": [r["attempt_id"] for r in subset.get("dynamic_attempts", [])]}
                  for name, content, subset, ids in packages],
    }
    output = Path(out_dir)
    output.mkdir(parents=True, exist_ok=True)
    old_files = []
    old_manifest = output / "manifest.json"
    if old_manifest.is_file():
        previous = json.loads(old_manifest.read_text(encoding="utf-8"))
        if previous.get("format") != manifest["format"]:
            raise ExportError("output manifest belongs to a different format")
        old_files = [entry["path"] for entry in previous.get("files", [])]
    paths = []
    for name, content, _, _ in packages:
        path = output / name
        path.write_bytes(content)
        paths.append(path)
    old_manifest.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    current = {p.name for p in paths}
    for name in old_files:
        # Only remove obsolete files previously owned by this export manifest.
        if name not in current and Path(name).name == name and name.endswith(("_runs.sql", "_attempts.sql")):
            (output / name).unlink(missing_ok=True)
    return paths
