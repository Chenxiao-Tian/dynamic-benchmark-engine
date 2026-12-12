"""Frozen, paired Context experiments with an all-attempt denominator.

This orchestration layer does not authenticate products or human reviewers. Its
product mode requires explicit provenance and review declarations; the report
retains that limitation. Built-in diagnostic runs never become product scores.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time
import uuid

from . import __version__
from .cli import AdapterError, AdapterTimeout, InvalidContextError, _read_context, _strict_json
from .core import canonical_json, digest, write_json
from .scenarios import catalog, evaluation_policy, scenario_for_instance, validate_instance
from .storage import Store
from .process_io import run_bounded

SCHEMA_VERSION = "1.0"
SLOTS = ("A", "B", "C")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_IID = re.compile(r"TDI-[0-9a-f]{24}\Z")
_LIMIT = 2_000_000


class InputChangedError(ValueError):
    """An input changed after the experiment was frozen."""


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve(base: Path, value: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Paths must be nonempty strings")
    p = Path(value)
    return (base / p).resolve() if not p.is_absolute() else p.resolve()


def _object(value, required, optional=(), *, name):
    if not isinstance(value, dict) or not set(required) <= set(value) or set(value) - set(required) - set(optional):
        raise ValueError(f"{name} must have fields {sorted(required)}; optional {sorted(optional)}")


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def _sha(value, name, nullable=False):
    if value is None and nullable:
        return
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError(f"{name} must be a SHA-256 hex digest")


def _snapshot(path: Path, snapshots: dict) -> None:
    snapshots[str(path)] = _file_sha(path) if path.is_file() else None


def _check_inputs(snapshots: dict) -> None:
    for name, expected in snapshots.items():
        p = Path(name)
        actual = _file_sha(p) if p.is_file() else None
        if actual != expected:
            raise InputChangedError(f"Frozen input changed: {p.name}")


def make_framework_config(suite_file, instances_dir, modes, *,
                          campaign_id="phase1-framework-diagnostics", repetitions=1) -> dict:
    """Build a diagnostic config; A/B/C are slots, not product/oracle roles."""
    if len(modes) != 3 or len(set(modes)) != 3:
        raise ValueError("Exactly three distinct diagnostic modes are required")
    suite_path = Path(suite_file).resolve()
    suite = _strict_json(suite_path.read_text(encoding="utf-8"))
    return {
        "schema_version": SCHEMA_VERSION, "campaign_id": campaign_id, "version": "1.0.0",
        "purpose": "framework_verification", "suite_file": str(suite_path),
        "instances_dir": str(Path(instances_dir).resolve()), "suite_sha256": _file_sha(suite_path),
        "evaluation": suite["evaluation"], "repetitions": repetitions,
        "controls": {"adapter_timeout_seconds": 30, "retry_budget": 0,
                     "downstream_model": "none_fixed_controller", "downstream_prompt_sha256": None,
                     "token_budget": None},
        "arms": [{"id": slot, "role": "diagnostic", "label": mode,
                  "source": {"kind": "builtin", "mode": mode},
                  "system": {"id": mode, "version": __version__, "model": "none_rule_based",
                             "prompt_sha256": None}} for slot, mode in zip(SLOTS, modes)],
        "note": "Three diagnostic slots only. These are not Without/With Totem/Oracle product arms."
    }


def _load_inputs(config: dict, base: Path):
    _object(config, {"schema_version", "campaign_id", "version", "purpose", "suite_file", "instances_dir",
                     "suite_sha256", "evaluation", "repetitions", "controls", "arms"},
            {"note", "review_manifest"}, name="campaign")
    if config["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Unsupported campaign schema_version")
    for field in ("campaign_id", "version"):
        _text(config[field], field)
    if config["purpose"] not in {"framework_verification", "product_evaluation"}:
        raise ValueError("Unknown campaign purpose")
    if type(config["repetitions"]) is not int or not 1 <= config["repetitions"] <= 100:
        raise ValueError("repetitions must be an integer from 1 through 100")
    control = config["controls"]
    _object(control, {"adapter_timeout_seconds", "retry_budget", "downstream_model",
                      "downstream_prompt_sha256", "token_budget"}, name="controls")
    timeout = control["adapter_timeout_seconds"]
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("adapter_timeout_seconds must be finite and positive")
    if type(control["retry_budget"]) is not int or control["retry_budget"] != 0:
        raise ValueError("This campaign version supports retry_budget=0; retries must be separate recorded attempts")
    if control["downstream_model"] != "none_fixed_controller" or control["downstream_prompt_sha256"] is not None:
        raise ValueError("This version executes a fixed simulator controller, not an arbitrary downstream model")
    budget = control["token_budget"]
    if budget is not None and (type(budget) is not int or budget <= 0):
        raise ValueError("token_budget must be null or a positive integer")
    _sha(config["suite_sha256"], "suite_sha256")
    suite_path = _resolve(base, config["suite_file"])
    if _file_sha(suite_path) != config["suite_sha256"]:
        raise InputChangedError("suite_sha256 does not match frozen suite bytes")
    suite = _strict_json(suite_path.read_text(encoding="utf-8"))
    if not isinstance(suite, dict):
        raise ValueError("Suite must be an object")
    for key in ("id", "version"):
        _text(suite.get(key), "suite." + key)
    ids = suite.get("instance_ids")
    if not isinstance(ids, list) or not ids or any(not isinstance(x, str) or not _IID.fullmatch(x) for x in ids):
        raise ValueError("Suite requires safe instance_ids")
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate instance_ids in suite")
    root = _resolve(base, config["instances_dir"])
    instances, snapshots = [], {}
    _snapshot(suite_path, snapshots)
    for iid in ids:
        path = root / (iid + ".json")
        instance = _strict_json(path.read_text(encoding="utf-8"))
        if not isinstance(instance, dict) or instance.get("id") != iid:
            raise ValueError("Instance filename does not match suite membership")
        errors = validate_instance(instance)
        if errors:
            raise ValueError("Invalid instance: " + "; ".join(errors))
        if not scenario_for_instance(instance).is_blind_safe(instance):
            raise ValueError("Legacy public identity is not permitted for paired experiments")
        instances.append(instance)
        _snapshot(path, snapshots)
    policy = evaluation_policy(instances)
    if suite.get("evaluation") != policy or config["evaluation"] != policy:
        raise ValueError("Suite and campaign must pin the current exact evaluation policy")
    arms = config["arms"]
    if not isinstance(arms, list) or len(arms) != 3 or [a.get("id") if isinstance(a, dict) else None for a in arms] != list(SLOTS):
        raise ValueError("Campaign must contain arms A, B, C in that order")
    product = config["purpose"] == "product_evaluation"
    for arm in arms:
        _object(arm, {"id", "role", "label", "source", "system"}, {"provenance"}, name="arm")
        _text(arm["label"], "arm.label")
        if product and arm["role"] != {"A": "without_totem", "B": "with_totem", "C": "reviewed_oracle"}[arm["id"]]:
            raise ValueError("Product arms must declare Without Totem / With Totem / reviewed Oracle roles")
        if not product and arm["role"] != "diagnostic":
            raise ValueError("Framework arms must use role=diagnostic, never product or oracle labels")
        system = arm["system"]
        _object(system, {"id", "version", "model", "prompt_sha256"}, name="system")
        for key in ("id", "version", "model"):
            _text(system[key], "system." + key)
        _sha(system["prompt_sha256"], "system.prompt_sha256", nullable=True)
        source = arm["source"]
        kind = source.get("kind") if isinstance(source, dict) else None
        if kind == "builtin":
            _object(source, {"kind", "mode"}, name="builtin source")
            if product:
                raise ValueError("Built-in rules cannot stand in for product or Oracle arms")
            if any(source["mode"] not in scenario_for_instance(i).modes for i in instances):
                raise ValueError("Diagnostic mode is not supported by every scenario in the suite")
        elif kind == "adapter":
            _object(source, {"kind", "command", "protocol"}, {"environment_keys", "artifacts"}, name="adapter source")
            _text(source["command"], "adapter.command")
            if not shlex.split(source["command"]):
                raise ValueError("Empty adapter command")
            if source["protocol"] not in {"context_v1", "context_with_telemetry_v1"}:
                raise ValueError("Unsupported adapter protocol")
            env_keys = source.get("environment_keys", [])
            if not isinstance(env_keys, list) or any(not isinstance(k, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", k) for k in env_keys):
                raise ValueError("environment_keys must be explicit uppercase environment variable names")
            artifacts = source.get("artifacts", {})
            if not isinstance(artifacts, dict) or (product and not artifacts):
                raise ValueError("Product adapters require a nonempty artifacts path-to-SHA256 map")
            for name, expected in artifacts.items():
                _sha(expected, "adapter artifact digest")
                artifact_path = _resolve(base, name)
                if _file_sha(artifact_path) != expected:
                    raise InputChangedError("Adapter artifact does not match frozen digest")
                _snapshot(artifact_path, snapshots)
        elif kind == "context_files":
            _object(source, {"kind", "directory"}, name="context source")
            folder = _resolve(base, source["directory"])
            for instance in instances:
                _snapshot(folder / (instance["world"]["task_id"] + ".json"), snapshots)
        else:
            raise ValueError("Unknown Context source kind")
        if product:
            if arm["id"] in {"A", "B"} and kind != "adapter":
                raise ValueError("A and B product runs require live external adapters")
            if arm["id"] == "C" and kind != "context_files":
                raise ValueError("Oracle uses reviewed public-Context files")
            p = arm.get("provenance")
            _object(p, {"declaration", "implementation_sha256", "evidence_refs"}, name="product provenance")
            if p["declaration"] != "caller_supplied_not_authenticated":
                raise ValueError("Product provenance is a caller declaration, not authentication")
            _sha(p["implementation_sha256"], "implementation_sha256")
            if kind == "adapter" and p["implementation_sha256"] not in source["artifacts"].values():
                raise ValueError("Implementation digest must identify a frozen local adapter artifact")
            if not isinstance(p["evidence_refs"], list) or not p["evidence_refs"] or any(not isinstance(x, str) or not x.strip() for x in p["evidence_refs"]):
                raise ValueError("Product provenance needs nonempty evidence_refs")
    review = None
    if product:
        if "review_manifest" not in config:
            raise ValueError("Product evaluation requires an Oracle human review manifest")
        review_path = _resolve(base, config["review_manifest"])
        review = _strict_json(review_path.read_text(encoding="utf-8"))
        _object(review, {"status", "basis", "contexts"}, name="review manifest")
        if review["status"] != "human_reviewed" or review["basis"] != "public_world_only":
            raise ValueError("Oracle review must declare human_reviewed and public_world_only")
        if not isinstance(review["contexts"], dict):
            raise ValueError("Review contexts must be a public-task-ID mapping")
        public_ids = {i["world"]["task_id"] for i in instances}
        if set(review["contexts"]) != public_ids:
            raise ValueError("Review must cover exactly this suite's public worlds")
        folder = _resolve(base, arms[2]["source"]["directory"])
        for instance in instances:
            world = scenario_for_instance(instance).public_world(instance)
            record = review["contexts"][world["task_id"]]
            _object(record, {"context_sha256", "public_sha256", "reviewer", "reviewed_at", "source_ids"}, name="reviewed Context")
            _text(record["reviewer"], "reviewer")
            _text(record["reviewed_at"], "reviewed_at")
            try:
                review_time = datetime.fromisoformat(record["reviewed_at"].replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("reviewed_at must be ISO 8601 with timezone") from exc
            if review_time.tzinfo is None:
                raise ValueError("reviewed_at must include a timezone")
            _sha(record["context_sha256"], "review.context_sha256")
            if record["public_sha256"] != instance["manifest"]["public_sha256"]:
                raise ValueError("Oracle review public material hash mismatch")
            path = folder / (world["task_id"] + ".json")
            if _file_sha(path) != record["context_sha256"]:
                raise ValueError("Oracle Context bytes do not match review")
            source_ids = record["source_ids"]
            if not isinstance(source_ids, list) or not source_ids or any(not isinstance(v, str) for v in source_ids) or not set(source_ids) <= {r["id"] for r in world["records"]}:
                raise ValueError("Oracle review references non-public evidence")
            context = _read_context(path)
            if scenario_for_instance(instance).validate_context(context):
                raise ValueError("Reviewed Oracle Context does not satisfy public schema")
        _snapshot(review_path, snapshots)
    elif "review_manifest" in config:
        raise ValueError("Framework verification cannot claim human-reviewed product Oracle")
    return suite, instances, snapshots, review


def _telemetry(value):
    allowed = {"input_tokens", "output_tokens", "model_calls", "retrieval_calls", "cost_usd", "request_id"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise InvalidContextError("Invalid telemetry fields")
    result = {key: None for key in allowed}
    for key, entry in value.items():
        if entry is None:
            continue
        if key == "request_id":
            if not isinstance(entry, str) or not entry.strip() or len(entry) > 512 or any(ord(ch) < 32 or ord(ch) == 127 for ch in entry):
                raise InvalidContextError("telemetry.request_id must be a nonempty bounded printable string or null")
        elif key == "cost_usd":
            if isinstance(entry, bool) or not isinstance(entry, (int, float)) or not math.isfinite(entry) or entry < 0:
                raise InvalidContextError("telemetry.cost_usd must be a finite nonnegative number or null")
        elif type(entry) is not int or entry < 0:
            raise InvalidContextError(f"telemetry.{key} must be a nonnegative integer or null")
        result[key] = entry
    result["source"] = "adapter_reported_not_authenticated"
    return result


def _unknown_telemetry():
    return {"input_tokens": None, "output_tokens": None, "model_calls": None,
            "retrieval_calls": None, "cost_usd": None, "request_id": None,
            "source": "not_instrumented"}


def _invoke(source, world, timeout, capture_dir):
    """Give trusted adapters only world; bound and retain observed success/error I/O."""
    argv = shlex.split(source["command"])
    safe_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if k in os.environ}
    safe_env.update({k: os.environ[k] for k in source.get("environment_keys", []) if k in os.environ})
    safe_env["PYTHONIOENCODING"] = "utf-8"
    capture = None
    try:
        with tempfile.TemporaryDirectory(prefix="totem-paired-adapter-") as cwd:
            capture = run_bounded(argv, canonical_json(world).encode("utf-8"), cwd=cwd,
                                  env=safe_env, timeout=timeout, limit=_LIMIT)
            if capture.reason == "timeout":
                raise AdapterTimeout(f"Adapter timed out after {timeout} seconds")
            if capture.reason == "stdout_limit":
                raise InvalidContextError("Adapter output exceeds 2 MB")
            if capture.reason == "stderr_limit":
                raise AdapterError("Adapter stderr exceeds 2 MB")
            if capture.returncode:
                raise AdapterError(f"Adapter exited with status {capture.returncode}; see retained stderr")
    except OSError:
        # The OS error may contain argv paths or operator-injected data.
        raise AdapterError("Adapter invocation failed; verify command and POSIX execution host") from None
    finally:
        capture_dir.mkdir(parents=True, exist_ok=True)
        (capture_dir / "stdout.bin").write_bytes(capture.stdout if capture else b"")
        (capture_dir / "stderr.bin").write_bytes(capture.stderr if capture else b"")
        write_json(capture_dir / "stdio.json", capture.receipt if capture else {
            "capture_schema_version": "2", "capture_complete": False,
            "termination_reason": "invocation_failed", "returncode": None, "retained_limit_bytes_each": _LIMIT,
            "stdout_bytes": 0, "stderr_bytes": 0,
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_sha256": hashlib.sha256(b"").hexdigest(), "truncated": False})
    try:
        output = _strict_json(capture.stdout.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise InvalidContextError("Adapter stdout must be a single valid UTF-8 JSON object") from exc
    if not isinstance(output, dict):
        raise InvalidContextError("Adapter output must be an object")
    if source["protocol"] == "context_with_telemetry_v1":
        if set(output) != {"context", "telemetry"}:
            raise InvalidContextError("Envelope must contain exactly context and telemetry")
        return output["context"], _telemetry(output["telemetry"])
    return output, _unknown_telemetry()


def _rate(n, d):
    return n / d if d else None


def _summary(rows, config, integrity_errors):
    arms = {}
    for arm in config["arms"]:
        selected = [r for r in rows if r["arm"] == arm["id"]]
        graded = [r for r in selected if r["grade"] is not None]
        n, k = len(selected), len(graded)
        metrics = {"label": arm["label"], "role": arm["role"], "attempts": n, "graded": k,
                   "statuses": dict(Counter(r["status"] for r in selected)), "evaluation_rate": _rate(k, n)}
        for key in ("context_pass", "task_pass", "passed", "business_success"):
            count = sum(bool(r["grade"][key]) for r in graded)
            metrics[key] = {"count": count, "all_attempt_rate": _rate(count, n), "graded_only_rate": _rate(count, k)}
        metrics["mean_scores_graded_only"] = {key: sum(r["grade"][key] for r in graded) / k if k else None
                                             for key in ("context_score", "task_score", "total_score")}
        metrics["critical_failure_attempts"] = sum(bool(r["grade"].get("critical_failures")) for r in graded)
        metrics["business_outcomes"] = dict(Counter(r["grade"]["business_outcome"] for r in graded))
        metrics["upstream_wall_seconds_total"] = sum(r["timing"]["upstream_seconds"] for r in selected)
        metrics["end_to_end_wall_seconds_total"] = sum(r["timing"]["end_to_end_seconds"] for r in selected)
        metrics["downstream_tool_calls_total"] = sum(r["downstream_tool_calls"] or 0 for r in selected)
        metrics["model_usage"] = {}
        for key in ("input_tokens", "output_tokens", "model_calls", "retrieval_calls", "cost_usd"):
            known = [r["usage"][key] for r in selected if r["usage"][key] is not None]
            metrics["model_usage"][key] = {"known_attempts": len(known), "unknown_attempts": n - len(known),
                                         "known_subtotal": sum(known) if known else None,
                                         "complete_total": sum(known) if len(known) == n and n else None}
        metrics["token_budget_compliance"] = dict(Counter(r["token_budget_compliance"] for r in selected))
        arms[arm["id"]] = metrics
    return {"purpose": config["purpose"], "evaluation": config["evaluation"],
            "attempts_total": len(rows), "graded_runs": sum(r["grade"] is not None for r in rows),
            "status_counts": dict(Counter(r["status"] for r in rows)), "arms": arms,
            "real_totem_runs": 0 if config["purpose"] == "framework_verification" else None,
            "declared_totem_completed_runs": sum(r["arm"] == "B" and r["status"] == "finished" for r in rows)
            if config["purpose"] == "product_evaluation" else 0,
            "product_identity_verified": False, "human_review_verified": False,
            "input_integrity_pass": not integrity_errors, "input_integrity_errors": integrity_errors,
            "formal_gate2_pass": False,
            "scope_note": ("Framework diagnostics, not product A/B/C or a reviewed Oracle." if config["purpose"] == "framework_verification"
                           else "External adapter comparison. Product identities, model/prompt controls, telemetry and human reviews are caller declarations requiring independent verification."),
            "interpretation": "Rates include every attempted call. Scores use only graded attempts. Missing cost/token telemetry is null, never assumed zero. Repetitions are repeated measurements, not independent semantic tasks."}


def _paired(rows, instances, repetitions):
    index = {(r["instance_id"], r["repetition"], r["arm"]): r for r in rows}
    paired = []
    for instance in instances:
        for repeat in range(repetitions):
            group = {slot: index.get((instance["id"], repeat, slot)) for slot in SLOTS}
            entry = {"instance_id": instance["id"], "public_task_id": instance["world"]["task_id"],
                     "scenario": instance["recipe"]["scenario"], "repetition": repeat,
                     "complete_graded_triplet": all(r and r["grade"] is not None for r in group.values())}
            for slot, row in group.items():
                entry[slot] = {"attempt_id": row["attempt_id"], "status": row["status"], "grade": row["grade"]} if row else None
            # No zero-filled scores for ungraded calls; failure-aware binary rates are separate.
            entry["paired_score_deltas"] = {}
            for left, right in (("B", "A"), ("C", "B")):
                l, r = group[left], group[right]
                entry["paired_score_deltas"][left + "_minus_" + right] = (
                    l["grade"]["total_score"] - r["grade"]["total_score"]
                    if l and r and l["grade"] is not None and r["grade"] is not None else None)
            paired.append(entry)
    return paired


def _write_csv(path, rows):
    fields = ["instance_id", "public_task_id", "scenario", "repetition", "arm", "label", "attempt_id", "status",
              "run_id", "context_score", "task_score", "total_score", "context_pass", "task_pass", "passed",
              "business_success", "business_outcome", "critical_failures", "upstream_seconds", "downstream_seconds",
              "end_to_end_seconds", "downstream_tool_calls", "input_tokens", "output_tokens", "model_calls",
              "retrieval_calls", "cost_usd", "usage_source", "token_budget_compliance", "error_type"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            value = {k: row.get(k) for k in fields}
            grade = row["grade"] or {}
            value.update({k: grade.get(k) for k in ("context_score", "task_score", "total_score", "context_pass",
                                                   "task_pass", "passed", "business_success", "business_outcome")})
            value["critical_failures"] = json.dumps(grade.get("critical_failures", []), ensure_ascii=False)
            value.update(row["timing"])
            value.update({k: row["usage"][k] for k in ("input_tokens", "output_tokens", "model_calls", "retrieval_calls", "cost_usd")})
            value["usage_source"] = row["usage"]["source"]
            value["error_type"] = (row["error"] or {}).get("type")
            # Prevent spreadsheet formula execution in string cells from candidate metadata.
            value = {k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v)
                     for k, v in value.items()}
            writer.writerow(value)


def _render_report(report, path):
    esc = lambda x: html.escape(str(x))
    s = report["summary"]
    sections = []
    for slot, arm in s["arms"].items():
        metrics = "".join(f"<tr><td>{esc(name)}</td><td>{arm[name]['count']}</td><td>{arm['attempts']}</td><td>{esc(arm[name]['all_attempt_rate'])}</td></tr>"
                          for name in ("context_pass", "task_pass", "passed", "business_success"))
        sections.append(f"<section><h2>{slot}: {esc(arm['label'])}</h2><p>{esc(arm['role'])}; attempted {arm['attempts']}; graded {arm['graded']}</p>"
                        f"<table><tr><th>Metric</th><th>Passes</th><th>All attempts</th><th>Rate</th></tr>{metrics}</table>"
                        f"<pre>{esc(json.dumps(arm, ensure_ascii=False, indent=2))}</pre></section>")
    entries = []
    for row in report["rows"]:
        grade = row["grade"]
        summary = f"{row['arm']} / {row['scenario']} / {row['instance_id']} / repetition {row['repetition']} / {row['status']}"
        entries.append(f"<details><summary>{esc(summary)}</summary><pre>{esc(json.dumps(row, ensure_ascii=False, indent=2))}</pre></details>")
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Totem paired campaign</title><style>body{{max-width:1120px;margin:32px auto;padding:0 20px;font:16px/1.6 system-ui,sans-serif;color:#172b3a;background:#f6f8fb}}h1{{font-size:30px}}section,details,.note{{background:white;border:1px solid #d9e1e8;padding:18px;margin:16px 0;border-radius:8px}}table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:9px;border-bottom:1px solid #ddd}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}}summary{{cursor:pointer;font-weight:600}}</style>
<h1>Totem paired campaign</h1><p>{esc(report['config']['campaign_id'])} / {esc(report['config']['version'])}</p>
<div class="note"><strong>{esc(s['scope_note'])}</strong><p>{esc(s['interpretation'])}</p><p>All attempts: {s['attempts_total']}; graded: {s['graded_runs']}. Formal G2 passed: false.</p></div>
<h2>Frozen evaluation policy</h2><pre>{esc(json.dumps(s['evaluation'], ensure_ascii=False, indent=2))}</pre>
{''.join(sections)}<h2>Every attempt and its evidence</h2>{''.join(entries)}
<p>This maintainer report contains evaluation evidence. It is not candidate input. See results.json and benchmark.sqlite3 for full traces and immutable grades.</p></html>"""
    path.write_text(page, encoding="utf-8")


def run_campaign(config: dict, out_dir, *, base_dir=".", config_source_path=None) -> dict:
    """Run a frozen suite; never overwrite and never omit a failed attempt."""
    config = deepcopy(config)
    canonical_json(config)  # Reject non-JSON / NaN configuration before creating output.
    base = Path(base_dir).resolve()
    suite, instances, input_hashes, review = _load_inputs(config, base)
    # Preserve the precise source bytes bound by suite_sha256, including benign
    # formatting. Re-serialization would make a valid frozen suite unauditable.
    suite_path = _resolve(base, config["suite_file"])
    suite_raw = suite_path.read_bytes()
    if (hashlib.sha256(suite_raw).hexdigest() != config["suite_sha256"]
            or input_hashes.get(str(suite_path)) != config["suite_sha256"]
            or _strict_json(suite_raw.decode("utf-8")) != suite):
        raise InputChangedError("Frozen suite changed during input validation")
    if config_source_path is not None:
        source_path = _resolve(base, str(config_source_path))
        source_config = _strict_json(source_path.read_text(encoding="utf-8"))
        if source_config != config:
            raise InputChangedError("Configuration object differs from source configuration")
        _snapshot(source_path, input_hashes)
    out = Path(out_dir).resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("Campaign output must be new or empty")
    out.mkdir(parents=True, exist_ok=True)
    try:
        out.chmod(0o700)
    except OSError:
        pass
    config_sha = digest(config)
    group_id = "TDG-" + uuid.uuid4().hex
    write_json(out / "config.json", config)
    (out / "suite.json").write_bytes(suite_raw)
    write_json(out / "input_manifest.json", {"config_sha256": config_sha, "files": input_hashes,
                                              "note": "Byte hashes, except config_sha256 uses canonical JSON."})
    rows, runs, attempts, integrity_errors = [], [], [], []
    started_at = datetime.now(timezone.utc).isoformat()
    start = time.perf_counter()
    with Store(out / "benchmark.sqlite3") as store:
        for scenario in sorted({i["recipe"]["scenario"] for i in instances}):
            store.register_components(catalog(scenario))
        for instance in instances:
            store.put_instance(instance)
        store.put_suite(suite)
        # Rotate order deterministically to reduce systematic order effects.
        for index, instance in enumerate(instances):
            spec = scenario_for_instance(instance)
            for repeat in range(config["repetitions"]):
                offset = (index + repeat) % len(config["arms"])
                order = config["arms"][offset:] + config["arms"][:offset]
                for arm in order:
                    mode = arm["id"] + ":" + arm["label"]
                    run_kind = "real_totem" if config["purpose"] == "product_evaluation" and arm["id"] == "B" else "framework_verification"
                    run_config = {"engine_version": __version__, **config["evaluation"],
                                  "suite_id": suite["id"], "suite_version": suite["version"],
                                  "run_group_id": group_id, "campaign_id": config["campaign_id"],
                                  "campaign_version": config["version"], "campaign_sha256": config_sha,
                                  "campaign_purpose": config["purpose"], "arm_role": arm["role"],
                                  "public_sha256": instance["manifest"]["public_sha256"],
                                  "system_id": arm["system"]["id"], "system_version": arm["system"]["version"],
                                  "arm": arm["id"], "repetition": repeat, "context_source": arm["source"]["kind"],
                                  "model": arm["system"]["model"], "prompt_sha256": arm["system"]["prompt_sha256"],
                                  "adapter_command_sha256": digest(arm["source"]["command"]) if arm["source"]["kind"] == "adapter" else None,
                                  "source_provenance": arm.get("provenance"), "controls": config["controls"]}
                    attempt_id = store.begin_attempt(instance["id"], mode, run_kind=run_kind, config=run_config)
                    capture_dir = out / "attempt_artifacts" / attempt_id
                    capture_dir.mkdir(parents=True, exist_ok=True)
                    timing = {"upstream_seconds": 0.0, "downstream_seconds": 0.0, "end_to_end_seconds": 0.0}
                    usage = _unknown_telemetry()
                    grade = context = execution = run = None
                    budget = config["controls"]["token_budget"]
                    budget_compliance = "unknown" if budget is not None else "not_configured"
                    error = None
                    t0 = time.perf_counter()
                    up_start = None
                    down_start = None
                    try:
                        _check_inputs(input_hashes)
                        before = digest(instance)
                        world = spec.public_world(instance)
                        write_json(capture_dir / "public_input.json", world)
                        up_start = time.perf_counter()
                        source = arm["source"]
                        if source["kind"] == "builtin":
                            context = spec.build_context(deepcopy(world), source["mode"])
                        elif source["kind"] == "context_files":
                            context = _read_context(_resolve(base, source["directory"]) / (world["task_id"] + ".json"))
                        else:
                            context, usage = _invoke(source, deepcopy(world), config["controls"]["adapter_timeout_seconds"], capture_dir)
                        timing["upstream_seconds"] = time.perf_counter() - up_start
                        up_start = None
                        # Account for observed cost even when Context is later invalid.
                        # This is post-call telemetry checking, not a remote hard cap.
                        if budget is not None:
                            observed = (usage["input_tokens"], usage["output_tokens"])
                            budget_compliance = ("unknown" if any(x is None for x in observed)
                                                 else "within_declared_budget" if sum(observed) <= budget else "exceeded_declared_budget")
                        _check_inputs(input_hashes)
                        errors = spec.validate_context(context)
                        if errors:
                            raise InvalidContextError("Invalid Context schema: " + "; ".join(errors))
                        write_json(capture_dir / "context.json", context)
                        down_start = time.perf_counter()
                        execution = spec.execute(deepcopy(world), deepcopy(context), deepcopy(instance["environment"]))
                        # Preserve real receipts and final state even if grading or
                        # later integrity/persistence checks fail. This is evidence,
                        # not a successful run or an invented grade.
                        write_json(capture_dir / "execution.json", execution)
                        grade = spec.grade(instance, context, execution)
                        timing["downstream_seconds"] = time.perf_counter() - down_start
                        down_start = None
                        if digest(instance) != before:
                            raise InputChangedError("Evaluation mutated the frozen in-memory instance")
                        _check_inputs(input_hashes)
                        run_id = store.commit_run(instance["id"], mode, context, execution, grade, config=run_config, run_kind=run_kind)
                        store.finish_attempt(attempt_id, "finished", run_id=run_id)
                        run = store.get_run(run_id)
                    except Exception as exc:
                        if up_start is not None:
                            timing["upstream_seconds"] = time.perf_counter() - up_start
                        if down_start is not None:
                            timing["downstream_seconds"] = time.perf_counter() - down_start
                        if isinstance(exc, InputChangedError):
                            integrity_errors.append(str(exc))
                        error = {"type": type(exc).__name__, "message": str(exc)[:2000]}
                        store.finish_attempt(attempt_id, getattr(exc, "status", "runner_error"), error=error)
                        grade = None
                    timing["end_to_end_seconds"] = time.perf_counter() - t0
                    attempt = store.get_attempt(attempt_id)
                    row = {"instance_id": instance["id"], "public_task_id": instance["world"]["task_id"],
                           "scenario": instance["recipe"]["scenario"], "arm": arm["id"], "label": arm["label"],
                           "repetition": repeat, "attempt_id": attempt_id, "status": attempt["status"],
                           "run_id": attempt["run_id"], "grade": grade, "error": error, "timing": timing, "usage": usage,
                           "token_budget_compliance": budget_compliance,
                           "downstream_tool_calls": sum(e.get("kind") == "tool_call" for e in execution["trace"]) if execution else None,
                           "artifact_directory": str(capture_dir.relative_to(out)),
                           "failed_checks": [c["id"] for c in grade["checks"] if c["applicable"] and not c["passed"]] if grade else []}
                    write_json(capture_dir / "measurement.json", row)
                    rows.append(row)
                    attempts.append(attempt)
                    if run:
                        runs.append(run)
        storage_summary = store.summary()
    try:
        _check_inputs(input_hashes)
    except InputChangedError as exc:
        integrity_errors.append(str(exc))
    report = {"schema_version": SCHEMA_VERSION, "audience": "maintainer", "generated_at": datetime.now(timezone.utc).isoformat(),
              "started_at": started_at, "engine_version": __version__, "run_group_id": group_id,
              "config": config, "config_sha256": config_sha, "suite": suite,
              "input_manifest": input_hashes, "review_declaration": review,
              "summary": _summary(rows, config, sorted(set(integrity_errors))),
              "wall_seconds": time.perf_counter() - start, "rows": rows, "attempts": attempts, "runs": runs,
              "pairs": _paired(rows, instances, config["repetitions"]), "storage": storage_summary}
    write_json(out / "results.json", report)
    write_json(out / "summary.json", report["summary"])
    write_json(out / "pairs.json", report["pairs"])
    _write_csv(out / "attempts.csv", rows)
    _render_report(report, out / "report.html")
    artifacts = {str(p.relative_to(out)): _file_sha(p) for p in sorted(out.rglob("*")) if p.is_file() and p.name != "manifest.json"}
    write_json(out / "manifest.json", {"schema_version": SCHEMA_VERSION, "sha256_scope": "exact file bytes; excludes this manifest",
                                       "config_sha256": config_sha, "artifacts": artifacts})
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run frozen paired Context experiments; preserve every attempt")
    parser.add_argument("--config", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        path = Path(args.config).resolve()
        config = _strict_json(path.read_text(encoding="utf-8"))
        report = run_campaign(config, args.out, base_dir=path.parent, config_source_path=path)
        print(json.dumps({"out": str(Path(args.out).resolve()), "summary": report["summary"]}, ensure_ascii=False, indent=2))
        return 0 if report["summary"]["input_integrity_pass"] and report["summary"]["graded_runs"] == report["summary"]["attempts_total"] else 2
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
