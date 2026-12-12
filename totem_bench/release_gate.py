"""Read-only, fail-closed campaign evidence and predeclared quality audit.

This CLI validates engineering evidence. Neither a checksum, a product label,
nor a successful machine audit authenticates a product or a human reviewer.
The product scope always requires a separate external acceptance decision.
Only closed campaign snapshots are supported, not live SQLite databases.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath
import re
import sqlite3
import sys

from . import __version__
from .cli import _strict_json
from .campaign import _paired, _summary, _telemetry, _unknown_telemetry
from .core import digest
from .eval_diagnostics import analyse_campaign_metrics
from .scenarios import scenario_for_instance
from .storage import Store

AUDIT_VERSION = "1.0.0"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_MAX_JSON = 128 * 1024 * 1024


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(part)
    return h.hexdigest()


def read(path):
    require(Path(path).stat().st_size <= _MAX_JSON, "JSON artifact exceeds audit size limit")
    result = _strict_json(Path(path).read_text(encoding="utf-8"))
    # This also catches overflowing exponents, not only literal NaN/Infinity.
    json.dumps(result, allow_nan=False)
    return result


def member(root, name):
    require(isinstance(name, str) and "\\" not in name, "Unsafe artifact path")
    p = PurePosixPath(name)
    require(not p.is_absolute() and p.parts and all(x not in {"", ".", ".."} for x in p.parts)
            and p.as_posix() == name, "Unsafe artifact path")
    path = root / name
    require(path.resolve().is_relative_to(root), "Artifact path escapes snapshot")
    require(all(not part.is_symlink() for part in [path, *path.parents] if part != root.parent),
            "Symlink is not a frozen artifact")
    return path


def verify_manifest(root, expected_sha):
    require(isinstance(expected_sha, str) and _SHA.fullmatch(expected_sha), "An externally retained manifest SHA-256 is required")
    require(root.is_dir() and not root.is_symlink(), "Campaign snapshot is not a regular directory")
    manifest_path = member(root, "manifest.json")
    require(manifest_path.is_file(), "Manifest must be a regular file")
    require(sha(manifest_path) == expected_sha, "Manifest does not match the retained hash anchor")
    manifest = read(manifest_path)
    require(isinstance(manifest, dict) and manifest.get("schema_version") == "1.0", "Unsupported campaign manifest")
    files = manifest.get("artifacts")
    require(isinstance(files, dict) and files, "Missing artifact manifest")
    actual = set()
    for path in root.rglob("*"):
        require(not path.is_symlink(), "Symlink in campaign snapshot")
        if path.is_file() and path != manifest_path:
            actual.add(path.relative_to(root).as_posix())
        else:
            require(path.is_dir() or path == manifest_path, "Non-regular campaign artifact")
    require(actual == set(files), "Manifest file set mismatch: missing or extra artifacts")
    required = {"config.json", "suite.json", "input_manifest.json", "results.json", "summary.json",
                "pairs.json", "benchmark.sqlite3", "attempts.csv", "report.html"}
    require(required <= actual, "Incomplete campaign bundle")
    for name, expected in files.items():
        require(isinstance(expected, str) and _SHA.fullmatch(expected), "Invalid artifact SHA-256")
        require(sha(member(root, name)) == expected, "Artifact hash mismatch: " + name)
    return manifest


def _timestamp(text):
    require(isinstance(text, str), "Missing timestamp")
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    require(value.tzinfo is not None, "Timestamp must contain a timezone")
    return value


def validate_policy(policy):
    fields = {"schema_version", "scope", "policy_id", "frozen_at", "campaign_config_sha256", "suite_sha256",
              "target_arm", "min_public_worlds", "min_repetitions", "min_all_required_pass_rate",
              "max_ungraded_rate", "max_critical_failures", "max_p95_seconds", "max_total_cost_usd",
              "require_complete_usage"}
    require(isinstance(policy, dict) and set(policy) == fields, "Quality policy must use the exact versioned fields")
    require(policy["schema_version"] == "1.0" and policy["scope"] in {"engineering", "product"}, "Unsupported quality policy")
    require(isinstance(policy["policy_id"], str) and bool(policy["policy_id"].strip()), "Policy ID required")
    _timestamp(policy["frozen_at"])
    for key in ("campaign_config_sha256", "suite_sha256"):
        require(isinstance(policy[key], str) and _SHA.fullmatch(policy[key]), "Policy must pin " + key)
    require(policy["target_arm"] in {"A", "B", "C"}, "Unknown target arm")
    for key in ("min_public_worlds", "min_repetitions"):
        require(type(policy[key]) is int and policy[key] > 0, key + " must be positive")
    require(type(policy["max_critical_failures"]) is int and policy["max_critical_failures"] == 0,
            "This release audit requires zero observed critical failures")
    for key in ("min_all_required_pass_rate", "max_ungraded_rate"):
        require(type(policy[key]) in (int, float) and math.isfinite(policy[key]) and 0 <= policy[key] <= 1,
                key + " must be a finite rate")
    for key in ("max_p95_seconds", "max_total_cost_usd"):
        value = policy[key]
        require(value is None or type(value) in (int, float) and math.isfinite(value) and value >= 0,
                key + " must be null or nonnegative finite")
    require(type(policy["require_complete_usage"]) is bool, "require_complete_usage must be boolean")
    if policy["scope"] == "product":
        require(policy["target_arm"] == "B" and policy["require_complete_usage"] is True
                and policy["max_p95_seconds"] is not None and policy["max_total_cost_usd"] is not None,
                "Product policy requires arm B, explicit latency/cost thresholds and complete usage")


def _verify_capture(folder, source, row):
    """Bind the retained transport bytes to the recorded Context and usage."""
    receipt = read(folder / "stdio.json")
    require(receipt.get("capture_schema_version") == "2", "Adapter audit requires bounded capture schema 2")
    require(receipt.get("returncode") is None or type(receipt["returncode"]) is int, "Invalid captured return code")
    require(type(receipt.get("capture_complete")) is bool and type(receipt.get("truncated")) is bool,
            "Capture flags must be booleans")
    raw = {}
    for stream in ("stdout", "stderr"):
        path = folder / (stream + ".bin")
        require(path.stat().st_size <= 2_000_000, "Retained adapter stream exceeds audit limit")
        raw[stream] = path.read_bytes()
        size, checksum = len(raw[stream]), hashlib.sha256(raw[stream]).hexdigest()
        if receipt.get("termination_reason") == "invocation_failed":
            require(size == receipt[stream + "_bytes"] == 0 and receipt[stream + "_sha256"] == checksum,
                    "Invocation failure has inconsistent capture")
        else:
            require(type(receipt.get(stream + "_retained_bytes")) is int and receipt.get(stream + "_retained_bytes") == size
                    and receipt.get(stream + "_retained_sha256") == checksum, "Retained adapter stream receipt mismatch")
            observed = receipt.get(stream + "_bytes")
            require(type(observed) is int and observed >= size, "Invalid observed stream length")
            require(type(receipt.get(stream + "_complete")) is bool, "Stream completeness must be boolean")
            if receipt[stream + "_complete"] or receipt["truncated"] is False:
                require(observed == size, "Complete or untruncated stream cannot claim unretained bytes")
            if observed == size:
                require(receipt.get(stream + "_sha256") == checksum, "Observed adapter stream hash mismatch")
    if receipt.get("termination_reason") != "invocation_failed":
        require(receipt["capture_complete"] == all(receipt[name + "_complete"] for name in raw), "Capture completeness contradiction")
        require(receipt["truncated"] == any(receipt[name + "_bytes"] > len(raw[name]) for name in raw), "Capture truncation contradiction")
    returned = receipt.get("termination_reason") is None and type(receipt.get("returncode")) is int and receipt["returncode"] == 0
    if row["status"] == "finished":
        require(returned and receipt.get("capture_complete") is True and receipt.get("truncated") is False
                and receipt.get("process_reaped") is True
                and all(receipt.get(name + "_complete") is True for name in raw), "Successful attempt has incomplete transport evidence")
    usage, context = _unknown_telemetry(), None
    if returned:
        try:
            parsed = _strict_json(raw["stdout"].decode("utf-8"))
            if isinstance(parsed, dict):
                if source["protocol"] == "context_with_telemetry_v1":
                    if set(parsed) == {"context", "telemetry"}:
                        usage, context = _telemetry(parsed["telemetry"]), parsed["context"]
                else:
                    context = parsed
        except (ValueError, UnicodeError):
            require(row["status"] != "finished", "Successful attempt has invalid raw stdout")
    require(usage == row["usage"], "Recorded telemetry differs from captured adapter response")
    if row["grade"] is not None:
        require(context == read(folder / "context.json"), "Recorded Context differs from captured adapter response")


def verify_snapshot(root, manifest_sha256):
    manifest = verify_manifest(root, manifest_sha256)
    report = read(root / "results.json")
    require(read(root / "config.json") == report["config"], "Config file/report mismatch")
    require(read(root / "suite.json") == report["suite"], "Suite file/report mismatch")
    require(read(root / "summary.json") == report["summary"], "Summary file/report mismatch")
    require(read(root / "pairs.json") == report["pairs"], "Pairs file/report mismatch")
    require(read(root / "input_manifest.json") == {"config_sha256": report["config_sha256"],
            "files": report["input_manifest"], "note": "Byte hashes, except config_sha256 uses canonical JSON."},
            "Input manifest file/report mismatch")
    require(manifest["config_sha256"] == report["config_sha256"] == digest(report["config"]), "Config digest mismatch")
    require(sha(root / "suite.json") == report["config"]["suite_sha256"], "Frozen suite digest mismatch")
    analysis = analyse_campaign_metrics(report)
    require(analysis["source_quality"]["comparison_allowed"] is True, "Ledger/config/input bindings are inconsistent")
    require(not analysis["source_quality"]["warnings"], "Diagnostic source warnings prevent acceptance")
    with Store(root / "benchmark.sqlite3", read_only=True) as store:
        require([r[0] for r in store.conn.execute("PRAGMA integrity_check")] == ["ok"], "SQLite integrity check failed")
        require(not store.conn.execute("PRAGMA foreign_key_check").fetchall(), "SQLite foreign key violation")
        attempts = {a["id"]: a for a in store.list_attempts()}
        runs = {r["id"]: r for r in store.list_runs()}
        require(attempts == {a["id"]: a for a in report["attempts"]}, "SQLite attempt ledger disagrees with report")
        require(runs == {r["id"]: r for r in report["runs"]}, "SQLite run ledger disagrees with report")
        suite = report["suite"]
        require(store.get_suite(suite["id"], suite["version"]) == suite, "SQLite suite disagrees with report")
        instances = {i["id"]: i for i in store.list_instances()}
        require(set(instances) == set(suite["instance_ids"]), "SQLite instances differ from planned suite")
        require(_summary(report["rows"], report["config"], []) == report["summary"],
                "Summary differs from all-attempt recomputation")
        require(_paired(report["rows"], [instances[i] for i in suite["instance_ids"]], report["config"]["repetitions"])
                == report["pairs"], "Pairing differs from all-attempt recomputation")
        sources = {a["id"]: a["source"] for a in report["config"]["arms"]}
        for row in report["rows"]:
            folder = member(root, row["artifact_directory"])
            require(folder.relative_to(root).as_posix() == "attempt_artifacts/" + row["attempt_id"], "Attempt directory mismatch")
            require(read(folder / "measurement.json") == row, "Per-attempt measurement mismatch")
            world = read(folder / "public_input.json")
            instance = instances[row["instance_id"]]
            spec = scenario_for_instance(instance)
            require(world == spec.public_world(instance), "Captured public input differs from frozen instance")
            require(digest(world) == attempts[row["attempt_id"]]["config"]["public_sha256"], "Captured public input hash mismatch")
            source = sources[row["arm"]]
            if source["kind"] == "adapter":
                _verify_capture(folder, source, row)
            else:
                require(row["usage"] == _unknown_telemetry(), "Non-instrumented source cannot claim usage")
            budget = report["config"]["controls"]["token_budget"]
            tokens = [row["usage"].get(k) for k in ("input_tokens", "output_tokens")]
            compliance = "not_configured" if budget is None else "unknown" if any(x is None for x in tokens) else (
                "within_declared_budget" if sum(tokens) <= budget else "exceeded_declared_budget")
            require(row["token_budget_compliance"] == compliance, "Recorded token budget label differs from observed usage")
            execution_file = folder / "execution.json"
            captured_execution = read(execution_file) if execution_file.exists() else None
            tool_calls = sum(e.get("kind") == "tool_call" for e in captured_execution["trace"]) if captured_execution else None
            require(row["downstream_tool_calls"] == tool_calls, "Tool-call count differs from captured execution")
            if row["grade"] is not None:
                run = runs[row["run_id"]]
                context, execution = read(folder / "context.json"), read(folder / "execution.json")
                require(context == run["context"] and execution == run["execution"], "Captured output/execution differs from ledger")
                require(spec.grade(instance, context, execution) == row["grade"], "Recorded grade differs from pinned evaluator replay")
    verify_manifest(root, manifest_sha256)  # Detect source changes during audit.
    return report, analysis, len(manifest["artifacts"])


def audit_campaign(source, *, manifest_sha256, policy):
    validate_policy(policy)
    original = Path(source).absolute()
    require(not original.is_symlink(), "Campaign root may not be a symlink")
    root = original.resolve()
    report, analysis, file_count = verify_snapshot(root, manifest_sha256)
    require(policy["campaign_config_sha256"] == report["config_sha256"] and
            policy["suite_sha256"] == report["config"]["suite_sha256"], "Quality policy is bound to different inputs")
    require(_timestamp(policy["frozen_at"]) <= _timestamp(report["started_at"]), "Quality policy must be declared before the campaign")
    selected = [r for r in report["rows"] if r["arm"] == policy["target_arm"]]
    n = len(selected)
    require(n > 0, "No target-arm attempts")
    ungraded = sum(r["grade"] is None for r in selected)
    passed = sum(r["grade"] is not None and r["grade"]["passed"] is True for r in selected)
    critical = sum(bool((r["grade"] or {}).get("critical_failures")) for r in selected)
    elapsed = [r["timing"]["end_to_end_seconds"] for r in selected]
    require(all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in elapsed), "Invalid attempt timing")
    p95 = sorted(elapsed)[math.ceil(.95 * n) - 1]
    usage_fields = ("input_tokens", "output_tokens", "model_calls", "retrieval_calls", "cost_usd")
    usage_missing = sum(any(r["usage"].get(key) is None for key in usage_fields) for r in selected)
    for row in selected:
        for key in usage_fields:
            v = row["usage"].get(key)
            require(v is None or (type(v) in ((int, float) if key == "cost_usd" else (int,))
                    and math.isfinite(v) and v >= 0), "Invalid recorded usage")
    costs = [r["usage"].get("cost_usd") for r in selected]
    cost_total = sum(costs) if all(x is not None for x in costs) else None
    require(cost_total is None or math.isfinite(cost_total), "Non-finite total cost")
    worlds = len({r["public_task_id"] for r in selected})
    checks = {"frozen_artifacts_and_ledger": True, "predeclared_policy_binding": True,
              "minimum_public_worlds": worlds >= policy["min_public_worlds"],
              "minimum_repetitions": report["config"]["repetitions"] >= policy["min_repetitions"],
              "all_required_pass_rate": passed / n >= policy["min_all_required_pass_rate"],
              "ungraded_rate": ungraded / n <= policy["max_ungraded_rate"],
              "zero_critical_failures": critical == 0,
              "latency": policy["max_p95_seconds"] is None or p95 <= policy["max_p95_seconds"],
              "cost": policy["max_total_cost_usd"] is None or cost_total is not None and cost_total <= policy["max_total_cost_usd"],
              "usage_coverage": not policy["require_complete_usage"] or usage_missing == 0}
    if policy["scope"] == "product":
        checks["product_campaign"] = report["config"]["purpose"] == "product_evaluation"
        checks["complete_graded_comparison"] = all(r["grade"] is not None for r in report["rows"])
        oracle_rows = [r for r in report["rows"] if r["arm"] == "C"]
        checks["oracle_all_required_pass"] = bool(oracle_rows) and all(r["grade"] is not None and r["grade"]["passed"] is True for r in oracle_rows)
        checks["known_token_budget"] = (report["config"]["controls"]["token_budget"] is not None and
            all(r["token_budget_compliance"] == "within_declared_budget" for r in selected))
        checks["request_receipts_present"] = all(isinstance(r["usage"].get("request_id"), str)
                                                 and bool(r["usage"]["request_id"].strip()) for r in selected)
    else:
        checks["engineering_scope"] = report["config"]["purpose"] == "framework_verification"
    machine_pass = all(checks.values())
    return {"schema_version": "1.0", "audit_version": AUDIT_VERSION, "engine_version": __version__,
            "audited_at": datetime.now(timezone.utc).isoformat(), "scope": policy["scope"],
            "status": "engineering_pass" if machine_pass and policy["scope"] == "engineering" else
                      "external_acceptance_required" if machine_pass else "blocked",
            "machine_checks_passed": machine_pass, "commercial_release_approved": False,
            "checks": checks, "failed_checks": [key for key, value in checks.items() if not value],
            "source_manifest_sha256": manifest_sha256, "source_config_sha256": report["config_sha256"],
            "policy_sha256": digest(policy), "policy": policy, "verified_files": file_count,
            "measurements": {"attempts": n, "public_worlds": worlds,
                "independent_semantic_tasks": None, "repetitions": report["config"]["repetitions"],
                "passed": passed, "ungraded": ungraded, "critical_failures": critical,
                "all_required_pass_rate": passed / n, "p95_end_to_end_seconds": p95,
                "p95_method": "nearest_rank_all_target_attempts_descriptive_only",
                "total_cost_usd": cost_total, "attempts_with_missing_usage": usage_missing},
            "external_acceptance_required": ["independent_human_semantic_calibration_and_dispute_resolution",
                "actual_product_identity_and_service_receipt_reconciliation", "same_input_model_budget_and_holdout_review",
                "deployment_isolation_access_controls_backup_restore_and_service_SLO_validation"],
            "limitations": ["Hashes and timestamps are integrity/declaration evidence, not authenticated identity or trusted time.",
                "Finite public-development world counts and repeated attempts are not independent sampling.",
                "A caller-selected policy is not a universal commercial quality standard or a deployment approval.",
                "Quality rate/latency/cost thresholds apply to the selected arm; comparison fairness still requires external acceptance.",
                "No product identity, human review, production latency, cost or privacy certification is inferred."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True, help="Hash retained by the coordinator outside the evidence directory")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New JSON report outside the evidence directory")
    args = parser.parse_args(argv)
    out = args.out.absolute()
    try:
        require(not out.exists() and not out.is_symlink(), "Refusing to overwrite audit output")
        require(not out.resolve().is_relative_to(args.source.resolve()), "Audit output must be separate from source evidence")
        result = audit_campaign(args.source, manifest_sha256=args.manifest_sha256, policy=read(args.policy))
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        print(json.dumps({"status": result["status"], "machine_checks_passed": result["machine_checks_passed"],
                          "commercial_release_approved": False, "report": str(out)}))
        return 0 if result["machine_checks_passed"] else 2
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc), "commercial_release_approved": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
