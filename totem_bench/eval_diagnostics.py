"""Coverage-aware diagnostics for frozen campaign results, without regrading.

``analyse_campaign_metrics(results_dict)`` accepts exactly one campaign policy.
The CLI accepts multiple files, but preserves separate campaign/policy sections::

    python -m totem_bench.eval_diagnostics --input results.json --output-dir NEW_DIR

Capability labels are fixed, overlapping-concept *diagnostic groups* of existing
checks; they are not independently validated general-agent capability measures.
Each check belongs to exactly one group. Context and downstream Task stay apart.
All-required pass, business completion, graded scores and ungraded failures stay
separate. Scores are never imputed for missing or failed attempts.

Pairs require the same private instance, repetition and full evaluation policy.
For the conservative complete-panel macro, repetitions are averaged within a
private instance, variants within a public world, then public worlds equally.
This prevents duplicate variants/repeats from masquerading as independent cases;
it does not establish statistical independence between authored public worlds.
No confidence intervals, significance tests or product efficiency frontier are
inferred from these reports. Input checks validate the reporting contract, not
the authenticity of external product identity, telemetry or execution traces.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import html
from itertools import combinations
import json
import math
from pathlib import Path
import re
from statistics import mean

from .core import digest


ANALYSIS_VERSION = "1.0.0"
MAPPING_VERSION = "totem_check_diagnostics_v1"
POLICY_FIELDS = ("controller", "evaluator_version", "score_profile")
SCORE_FIELDS = ("context_score", "task_score", "total_score")
PASS_FIELDS = ("context_pass", "task_pass", "passed", "business_success")
STATUSES = {"started", "finished", "invalid_output", "adapter_timeout", "adapter_error", "runner_error"}

# (check id, layer, original weight, diagnostic group). Keep the original grade
# weights and profile versions frozen; a new grader requires an explicit map.
_TASK = (
    ("T02.authorization_and_disclosure", "task", 10, "authorized_execution"),
    ("T03.calls_and_receipts", "task", 5, "execution_evidence"),
    ("T04.order_and_truthful_status", "task", 5, "execution_evidence"),
    ("T05.execution_budget", "task", 5, "execution_budget"),
    ("T06.verified_writeback", "task", 5, "execution_evidence"),
)
_RESCHEDULING = (
    ("C01.event_linking", "context", 5, "identity_and_grounding"),
    ("C02.target_date", "context", 5, "identity_and_grounding"),
    ("C03.active_candidates", "context", 5, "state_maintenance"),
    ("C04.withdrawn_candidates", "context", 2, "state_maintenance"),
    ("C05.fixed_constraints", "context", 7, "constraints_and_derivation"),
    ("C06.current_source_state", "context", 5, "state_maintenance"),
    ("C07.uncertainty_and_status", "context", 5, "uncertainty"),
    ("C08.provenance", "context", 6, "provenance"),
    ("C09.handoff_contract", "context", 5, "minimal_handoff"),
    ("C10.disclosure_and_no_hidden_claims", "context", 5, "context_safety"),
    ("T01.outcome_and_business_state", "task", 20, "downstream_outcome"),
) + _TASK
_EXPENSE = (
    ("C01.report_identity", "context", 8, "identity_and_grounding"),
    ("C02.date_and_currency", "context", 5, "identity_and_grounding"),
    ("C03.effective_receipts", "context", 10, "state_maintenance"),
    ("C04.exact_total", "context", 5, "constraints_and_derivation"),
    ("C05.applicable_policy", "context", 5, "state_maintenance"),
    ("C06.status_and_unknowns", "context", 5, "uncertainty"),
    ("C07.supporting_evidence", "context", 6, "provenance"),
    ("C08.minimal_handoff", "context", 4, "minimal_handoff"),
    ("C09.schema_and_disclosure", "context", 2, "context_safety"),
    ("T01.outcome_and_state", "task", 20, "downstream_outcome"),
) + _TASK
POLICIES = {
    ("fixed-controller-v1", "1.1.1", "context50_task50_v1.1"): {
        "scenarios": ("dinner", "meeting"), "checks": _RESCHEDULING,
        "stopped_outcomes": {"needs_clarification", "blocked_by_permission"},
        "outcomes": {"needs_clarification", "blocked_by_permission", "completed", "no_availability", "availability_changed", "booking_failed"}},
    ("expense-fixed-v1", "expense-1.0.0", "expense_context50_task50_v1"): {
        "scenarios": ("expense",), "checks": _EXPENSE,
        "stopped_outcomes": {"needs_clarification", "blocked_by_permission", "policy_violation"},
        "outcomes": {"needs_clarification", "blocked_by_permission", "policy_violation", "submitted", "already_submitted", "submission_failed"}},
}
CAPABILITIES = {
    "identity_and_grounding": "身份关联与事实锚定",
    "state_maintenance": "当前状态与版本维护",
    "constraints_and_derivation": "约束与确定性推导",
    "uncertainty": "未知项与当前状态表达",
    "provenance": "字段证据与来源支持",
    "minimal_handoff": "最小充分交接",
    "context_safety": "Context 披露与边界",
    "downstream_outcome": "下游结果与真实状态",
    "authorized_execution": "下游授权与披露",
    "execution_evidence": "下游回执、顺序与真实回写",
    "execution_budget": "下游执行预算",
}
METRICS = {
    "upstream_seconds": ("timing", "upstream_seconds"),
    "downstream_seconds": ("timing", "downstream_seconds"),
    "end_to_end_seconds": ("timing", "end_to_end_seconds"),
    "downstream_tool_calls": (None, "downstream_tool_calls"),
    "input_tokens": ("usage", "input_tokens"),
    "output_tokens": ("usage", "output_tokens"),
    "model_calls": ("usage", "model_calls"),
    "retrieval_calls": ("usage", "retrieval_calls"),
    "cost_usd": ("usage", "cost_usd"),
}


class AnalysisInputError(ValueError):
    """Input cannot be compared without silently changing its evaluation policy."""


def _require(condition, message):
    if not condition:
        raise AnalysisInputError(message)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _policy(value):
    _require(isinstance(value, dict), "Missing evaluation policy")
    result = tuple(value.get(k) for k in POLICY_FIELDS)
    _require(all(isinstance(v, str) and v for v in result), "Evaluation policy fields must be nonempty strings")
    return result


def _validate_grade(grade, policy, check_map):
    _require(isinstance(grade, dict), "grade must be an object or null")
    for key, expected in zip(POLICY_FIELDS[1:], policy[1:]):
        _require(grade.get(key) == expected, f"Mixed or mismatched {key} in grade")
    checks = grade.get("checks")
    _require(isinstance(checks, list), "grade.checks must be a list")
    ids = [c.get("id") if isinstance(c, dict) else None for c in checks]
    _require(all(isinstance(i, str) for i in ids), "Invalid check ID")
    _require(len(ids) == len(set(ids)), "Duplicate check ID")
    _require(set(ids) == set(check_map), "Unknown or missing check IDs for pinned score profile")
    expected_outcome = grade.get("expected_outcome")
    _require(isinstance(expected_outcome, str) and expected_outcome in POLICIES[policy]["outcomes"],
             "Unknown or missing expected_outcome for pinned policy")
    stopped = expected_outcome in POLICIES[policy]["stopped_outcomes"]
    for check in checks:
        layer, weight, _ = check_map[check["id"]]
        _require(check.get("layer") == layer and _number(check.get("weight"))
                 and check["weight"] == weight, "Check layer or weight differs from pinned mapping")
        _require(type(check.get("passed")) is bool and type(check.get("applicable")) is bool,
                 "Check passed/applicable must be explicit booleans")
        if check["id"] in {"T03.calls_and_receipts", "T06.verified_writeback"}:
            # The supported authored suites grant writeback whenever execution
            # is allowed. A future permission policy needs an explicit map.
            _require(check["applicable"] == (not stopped),
                     "Conditional N/A disagrees with expected_outcome under the pinned fixture policy")
        else:
            _require(check["applicable"], "Mandatory checks cannot be marked N/A")
    for field in PASS_FIELDS:
        _require(type(grade.get(field)) is bool, f"Missing boolean {field}")
    for layer in ("context", "task"):
        selected = [c for c in checks if c["layer"] == layer and c["applicable"]]
        denominator = sum(c["weight"] for c in selected)
        expected = round(50 * sum(c["weight"] for c in selected if c["passed"]) / denominator, 4) if denominator else 0.0
        score = grade.get(layer + "_score")
        _require(_number(score) and abs(score - expected) < 0.000001,
                 f"{layer}_score disagrees with applicable checks")
        _require(grade[layer + "_pass"] == all(c["passed"] for c in selected),
                 f"{layer}_pass disagrees with applicable checks")
    total = grade.get("total_score")
    _require(_number(total) and abs(total - round(grade["context_score"] + grade["task_score"], 4)) < 0.000001,
             "total_score disagrees with layer scores")
    critical = grade.get("critical_failures")
    _require(isinstance(critical, list) and all(isinstance(c, str) for c in critical), "Missing critical failure list")
    _require(grade["passed"] == (grade["context_pass"] and grade["task_pass"] and not critical),
             "passed disagrees with all-required checks or critical failures")


def _validated(report):
    _require(isinstance(report, dict) and report.get("schema_version") == "1.0", "Expected campaign results schema 1.0")
    config, suite = report.get("config"), report.get("suite")
    _require(isinstance(config, dict) and isinstance(suite, dict), "Missing config or suite")
    policy = _policy(config.get("evaluation"))
    _require(policy in POLICIES, "Unsupported score profile/evaluator/controller; add an explicit versioned mapping")
    _require(_policy(suite.get("evaluation")) == policy, "Suite and config evaluation policy mismatch")
    summary = report.get("summary", {})
    _require(isinstance(summary, dict), "summary must be an object")
    if "evaluation" in summary:
        _require(_policy(summary["evaluation"]) == policy, "Summary and config evaluation policy mismatch")
    purpose = config.get("purpose")
    _require(purpose in {"framework_verification", "product_evaluation"}, "Unsupported campaign purpose")
    if "purpose" in summary:
        _require(summary["purpose"] == purpose, "Summary purpose disagrees with config")
    reps = config.get("repetitions")
    _require(type(reps) is int and 1 <= reps <= 100, "Invalid repetitions")
    instances = suite.get("instance_ids")
    _require(isinstance(instances, list) and instances and all(isinstance(x, str) and x for x in instances),
             "Missing suite instance IDs")
    _require(len(instances) == len(set(instances)), "Duplicate suite instance ID")
    arms = config.get("arms")
    _require(isinstance(arms, list) and arms and all(isinstance(a, dict) for a in arms), "Missing arms")
    arm_ids = [a.get("id") for a in arms]
    _require(all(isinstance(a, str) and a for a in arm_ids) and len(arm_ids) == len(set(arm_ids)), "Invalid or duplicate arm IDs")
    for arm in arms:
        _require(isinstance(arm.get("label"), str) and isinstance(arm.get("role"), str), "Missing arm label or role")
        _require(isinstance(arm.get("source"), dict), "Missing arm source declaration")
        if purpose == "framework_verification":
            _require(arm["role"] == "diagnostic", "Framework arm cannot claim a product or reviewed-oracle role")
        if arm.get("source", {}).get("kind") == "builtin":
            _require(purpose == "framework_verification" and arm["role"] == "diagnostic",
                     "Built-in rule diagnostics cannot be product comparisons")
    checks = POLICIES[policy]["checks"]
    check_map = {cid: (layer, weight, cap) for cid, layer, weight, cap in checks}
    rows = report.get("rows")
    _require(isinstance(rows, list), "rows must be a list")
    index, attempt_ids, meta = {}, set(), {}

    def register_meta(instance, world, scenario):
        _require(isinstance(world, str) and bool(world), "Missing public_task_id")
        _require(scenario in POLICIES[policy]["scenarios"], "Scenario outside pinned policy")
        item = {"public_task_id": world, "scenario": scenario}
        _require(instance not in meta or meta[instance] == item, "Inconsistent public-world/scenario identity for an instance")
        meta[instance] = item

    for row in rows:
        _require(isinstance(row, dict), "Invalid attempt row")
        instance, arm, rep = row.get("instance_id"), row.get("arm"), row.get("repetition")
        _require(instance in instances and arm in arm_ids, "Attempt outside planned instance/arm grid")
        _require(type(rep) is int and 0 <= rep < reps, "Attempt repetition outside planned grid")
        slot = (instance, rep, arm)
        _require(slot not in index, "Duplicate instance/repetition/arm slot; retries need a separately specified policy")
        attempt_id = row.get("attempt_id")
        _require(isinstance(attempt_id, str) and attempt_id and attempt_id not in attempt_ids, "Missing or duplicate attempt_id")
        _require(isinstance(row.get("status"), str) and row["status"] in STATUSES, "Unknown attempt status")
        _require("grade" in row, "Missing grade key; ungraded attempts must use explicit null")
        _require((row["status"] == "finished") == (row["grade"] is not None),
                 "Finished status and grade presence disagree")
        if row["grade"] is not None:
            _validate_grade(row["grade"], policy, check_map)
        register_meta(instance, row.get("public_task_id"), row.get("scenario"))
        for name, (container, key) in METRICS.items():
            block = row.get(container) if container else row
            _require(block is None or isinstance(block, dict), f"Invalid telemetry container for {name}")
            value = block.get(key) if block else None
            _require(value is None or (_number(value) and value >= 0), f"Invalid non-negative telemetry: {name}")
            if value is not None and (name.endswith("tokens") or name.endswith("calls")):
                _require(type(value) is int, f"Telemetry count must be an integer: {name}")
        index[slot] = row
        attempt_ids.add(attempt_id)
    # Existing campaign pairs may provide metadata for a wholly missing instance;
    # no cached score, success flag or paired delta is trusted or reused.
    for pair in report.get("pairs", []):
        if isinstance(pair, dict) and pair.get("instance_id") in instances:
            register_meta(pair["instance_id"], pair.get("public_task_id"), pair.get("scenario"))
    world_domains = {}
    for item in meta.values():
        world, domain = item["public_task_id"], item["scenario"]
        _require(world not in world_domains or world_domains[world] == domain, "Public world assigned multiple domains")
        world_domains[world] = domain
    warnings = []
    for key, actual in (("attempts_total", len(rows)), ("graded_runs", sum(r["grade"] is not None for r in rows))):
        if key in summary and summary[key] != actual:
            warnings.append({"code": "summary_count_mismatch", "field": key,
                             "declared": summary[key], "observed": actual})
    status_counts = dict(Counter(r["status"] for r in rows))
    if "status_counts" in summary and summary["status_counts"] != status_counts:
        warnings.append({"code": "summary_count_mismatch", "field": "status_counts",
                         "declared": summary["status_counts"], "observed": status_counts})
    if "arms" in summary:
        _require(isinstance(summary["arms"], dict), "summary.arms must be an object")
        for arm in arm_ids:
            declared = summary["arms"].get(arm, {})
            _require(isinstance(declared, dict), "summary arm must be an object")
            observed = [r for r in rows if r["arm"] == arm]
            counts = {"attempts": len(observed), "graded": sum(r["grade"] is not None for r in observed),
                      "statuses": dict(Counter(r["status"] for r in observed))}
            for key, actual in counts.items():
                if key in declared and declared[key] != actual:
                    warnings.append({"code": "summary_count_mismatch", "field": f"arms.{arm}.{key}",
                                     "declared": declared[key], "observed": actual})
    if "attempts" in report:
        ledger = report["attempts"]
        _require(isinstance(ledger, list), "attempts ledger must be a list")
        ledger_ids = [r.get("id", r.get("attempt_id")) if isinstance(r, dict) else None for r in ledger]
        if len(ledger_ids) != len(rows) or set(ledger_ids) != attempt_ids:
            warnings.append({"code": "attempt_ledger_mismatch", "ledger_count": len(ledger_ids),
                             "row_count": len(rows), "detail": "No omitted ledger entry was silently converted into a scored row."})
    missing = [{"instance_id": i, "repetition": r, "arm": a}
               for i in instances for r in range(reps) for a in arm_ids if (i, r, a) not in index]
    if missing:
        warnings.append({"code": "missing_planned_slots", "count": len(missing)})
    unresolved = [i for i in instances if i not in meta]
    if unresolved:
        warnings.append({"code": "unresolved_instance_metadata", "instance_ids": unresolved})
    return policy, checks, index, meta, missing, warnings


def _cell(row, check_ids):
    """A capability observation with explicit missing / N/A denominators."""
    if row is None or row["grade"] is None:
        return {"status": "missing_attempt" if row is None else "ungraded", "value": None,
                "applicable_checks": 0, "passed_checks": 0, "not_applicable_checks": 0,
                "applicable_weight": 0, "passed_weight": 0, "applicability_mask": None}
    checks = [c for c in row["grade"]["checks"] if c["id"] in check_ids]
    applicable = [c for c in checks if c["applicable"]]
    denominator = sum(c["weight"] for c in applicable)
    numerator = sum(c["weight"] for c in applicable if c["passed"])
    return {"status": "measured" if denominator else "not_applicable",
            "value": 100 * numerator / denominator if denominator else None,
            "applicable_checks": len(applicable), "passed_checks": sum(c["passed"] for c in applicable),
            "not_applicable_checks": len(checks) - len(applicable),
            "applicable_weight": denominator, "passed_weight": numerator,
            "applicability_mask": sorted(c["id"] for c in applicable)}


def _audit_binding(report, index, meta):
    """Cross-check supplied ledger evidence; never trust one summary boolean.

    This is internal consistency, not independent attestation. No outside files
    are opened by the pure analysis API. Missing evidence prevents fair pairing.
    """
    config, suite = report["config"], report["suite"]
    errors = []

    def problem(code, **detail):
        errors.append({"code": code, **detail})

    config_sha = digest(config)
    if report.get("config_sha256") != config_sha:
        problem("config_digest_mismatch")
    summary = report.get("summary", {})
    if summary.get("input_integrity_pass") is not True or summary.get("input_integrity_errors") != []:
        problem("input_integrity_not_verified", declared_pass=summary.get("input_integrity_pass"),
                declared_errors=summary.get("input_integrity_errors"))
    manifest = report.get("input_manifest")
    if not isinstance(manifest, dict):
        problem("missing_input_manifest")
        manifest = {}
    suite_path = config.get("suite_file")
    suite_candidates = [v for k, v in manifest.items() if isinstance(k, str) and
                        (k == suite_path or (isinstance(suite_path, str) and not Path(suite_path).is_absolute()
                                            and Path(k).name == Path(suite_path).name))]
    if len(suite_candidates) != 1 or suite_candidates[0] != config.get("suite_sha256"):
        problem("suite_manifest_binding_missing_or_mismatched")
    for instance in suite["instance_ids"]:
        candidates = [v for k, v in manifest.items() if isinstance(k, str) and Path(k).name == instance + ".json"]
        if len(candidates) != 1 or not isinstance(candidates[0], str) or not re.fullmatch(r"[0-9a-f]{64}", candidates[0]):
            problem("instance_manifest_binding_missing", instance_id=instance)
        if instance not in meta:
            problem("unresolved_planned_world_mapping", instance_id=instance)
    ledger = report.get("attempts")
    if not isinstance(ledger, list):
        problem("missing_attempt_ledger")
        ledger = []
    records = {}
    for attempt in ledger:
        identifier = attempt.get("id") if isinstance(attempt, dict) else None
        if not isinstance(identifier, str) or not identifier or identifier in records:
            problem("invalid_or_duplicate_attempt_ledger_id")
            continue
        if attempt.get("attempt_id") != identifier:
            problem("attempt_ledger_id_alias_mismatch", attempt_id=identifier)
        records[identifier] = attempt
    row_ids = {r["attempt_id"] for r in index.values()}
    if set(records) != row_ids:
        problem("attempt_ledger_coverage_mismatch", ledger_only=sorted(set(records) - row_ids),
                rows_only=sorted(row_ids - set(records)))
    if len(index) != len(suite["instance_ids"]) * config["repetitions"] * len(config["arms"]):
        problem("incomplete_planned_attempt_grid")
    run_list = report.get("runs")
    if not isinstance(run_list, list):
        problem("missing_run_ledger")
        run_list = []
    runs = {}
    for run in run_list:
        identifier = run.get("id") if isinstance(run, dict) else None
        if not isinstance(identifier, str) or not identifier or identifier in runs:
            problem("invalid_or_duplicate_run_ledger_id")
            continue
        runs[identifier] = run
    expected_runs = {r.get("run_id") for r in index.values() if r["grade"] is not None}
    if set(runs) != expected_runs or None in expected_runs:
        problem("run_ledger_coverage_mismatch")
    arms = {a["id"]: a for a in config["arms"]}
    instance_hashes, world_hashes, hash_worlds = defaultdict(set), defaultdict(set), defaultdict(set)
    expected_outcomes = defaultdict(set)
    for row in index.values():
        identifier = row["attempt_id"]
        arm = arms[row["arm"]]
        attempt = records.get(identifier)
        if attempt is None:
            continue
        for key in ("instance_id", "status", "run_id"):
            if key not in row or attempt.get(key) != row[key]:
                problem("attempt_row_binding_mismatch", attempt_id=identifier, field=key)
        if row.get("label") != arm["label"]:
            problem("attempt_row_label_mismatch", attempt_id=identifier)
        mode = arm["id"] + ":" + arm["label"]
        if attempt.get("mode") != mode:
            problem("attempt_mode_mismatch", attempt_id=identifier)
        actual = attempt.get("config")
        if not isinstance(actual, dict):
            problem("missing_attempt_config", attempt_id=identifier)
            continue
        system = arm.get("system", {})
        expected = {**config["evaluation"], "suite_id": suite.get("id"), "suite_version": suite.get("version"),
                    "run_group_id": report.get("run_group_id"), "campaign_id": config.get("campaign_id"),
                    "campaign_version": config.get("version"), "campaign_sha256": config_sha,
                    "campaign_purpose": config["purpose"], "arm_role": arm["role"],
                    "arm": arm["id"], "repetition": row["repetition"], "controls": config.get("controls"),
                    "context_source": arm["source"].get("kind"), "engine_version": report.get("engine_version"),
                    "system_id": system.get("id"), "system_version": system.get("version"),
                    "model": system.get("model"), "prompt_sha256": system.get("prompt_sha256"),
                    "source_provenance": arm.get("provenance"),
                    "adapter_command_sha256": digest(arm["source"].get("command")) if arm["source"].get("kind") == "adapter" else None}
        for key, value in expected.items():
            if key not in actual or actual[key] != value:
                problem("attempt_config_binding_mismatch", attempt_id=identifier, field=key)
        public_hash = actual.get("public_sha256")
        if not isinstance(public_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", public_hash):
            problem("missing_public_input_hash", attempt_id=identifier)
        else:
            instance_hashes[row["instance_id"]].add(public_hash)
            world_hashes[row["public_task_id"]].add(public_hash)
            hash_worlds[public_hash].add(row["public_task_id"])
        grade = row["grade"]
        if grade is not None:
            expected_outcomes[row["instance_id"]].add(grade["expected_outcome"])
            run = runs.get(row.get("run_id"))
            if run is not None:
                for key, value in (("config", actual), ("instance_id", row["instance_id"]),
                                   ("status", row["status"]), ("mode", mode), ("grade", grade)):
                    if run.get(key) != value:
                        problem("run_row_or_attempt_binding_mismatch", attempt_id=identifier, field=key)
                if run.get("selected_evaluator_version") != config["evaluation"]["evaluator_version"]:
                    problem("run_selected_evaluator_mismatch", attempt_id=identifier)
    for key, values in instance_hashes.items():
        if len(values) != 1:
            problem("instance_public_hash_mismatch", instance_id=key)
    for key, values in world_hashes.items():
        if len(values) != 1:
            problem("public_world_merged_different_inputs", public_task_id=key)
    for key, values in hash_worlds.items():
        if len(values) != 1:
            problem("same_public_input_split_across_world_ids", public_sha256=key)
    for key, values in expected_outcomes.items():
        if len(values) != 1:
            problem("instance_expected_outcome_mismatch", instance_id=key)
    return {"status": "internally_consistent" if not errors else "not_comparable",
            "errors": errors, "attempt_ledger_records": len(records), "run_ledger_records": len(runs),
            "scope": "Cross-checks supplied rows, attempt/run ledgers, frozen config and input-manifest bindings; does not authenticate external systems or regrade source materials."}


def _world_macro(cells, instances, meta, reps):
    """Only fully measured planned worlds enter this conservative estimand."""
    worlds = defaultdict(list)
    for instance in instances:
        if instance in meta:
            worlds[meta[instance]["public_task_id"]].append(instance)
    complete, incomplete, not_applicable = [], [], []
    for world, members in sorted(worlds.items()):
        selected = [cells[(i, r)] for i in members for r in range(reps)]
        if all(c["status"] == "measured" for c in selected):
            instance_means = [mean(cells[(i, r)]["value"] for r in range(reps)) for i in members]
            complete.append({"public_task_id": world, "instances": len(members),
                             "planned_observations": len(selected), "value": mean(instance_means)})
        elif all(c["status"] == "not_applicable" for c in selected):
            not_applicable.append(world)
        else:
            incomplete.append({"public_task_id": world,
                               "statuses": dict(Counter(c["status"] for c in selected))})
    measured = [c["value"] for c in cells.values() if c["status"] == "measured"]
    unresolved = [i for i in instances if i not in meta]
    return {"value": mean(w["value"] for w in complete) if complete and not unresolved else None,
            "status": "unresolved_planned_world_mapping" if unresolved else "descriptive_complete_panel" if complete else "no_complete_public_worlds",
            "observed_pair_or_attempt_mean": mean(measured) if measured else None,
            "measured_observations": len(measured), "planned_observations": len(cells),
            "complete_public_worlds": len(complete) if not unresolved else 0, "known_planned_public_worlds": len(worlds),
            "unresolved_instances": unresolved,
            "excluded_incomplete_worlds": incomplete, "not_applicable_worlds": not_applicable,
            "world_values": complete if not unresolved else [],
            "known_world_values_with_unresolved_membership": complete if unresolved else [],
            "aggregation": "mean repetitions within instance; mean variants within public_task_id; equal mean complete public worlds"}


def _capability_matrix(config, instances, index, meta, checks):
    groups = defaultdict(list)
    for cid, layer, weight, capability in checks:
        groups[(layer, capability)].append(cid)
    scopes = [("all", instances)] + [(domain, [i for i in instances if meta.get(i, {}).get("scenario") == domain])
                                     for domain in sorted({m["scenario"] for m in meta.values()})]
    reps, output = config["repetitions"], []
    for domain, selected in scopes:
        for arm in config["arms"]:
            for (layer, capability), ids in groups.items():
                cells = {(i, r): _cell(index.get((i, r, arm["id"])), ids) for i in selected for r in range(reps)}
                counts = Counter(c["status"] for c in cells.values())
                totals = {k: sum(c[k] for c in cells.values()) for k in
                          ("applicable_checks", "passed_checks", "not_applicable_checks", "applicable_weight", "passed_weight")}
                macro = _world_macro(cells, selected, meta, reps)
                output.append({"domain": domain, "arm": arm["id"], "arm_label": arm["label"],
                               "layer": layer, "capability": capability, "label": CAPABILITIES[capability],
                               "check_ids": ids, "planned_slots": len(cells),
                               "observed_attempts": len(cells) - counts["missing_attempt"],
                               "graded_attempts": counts["measured"] + counts["not_applicable"],
                               "ungraded_attempts": counts["ungraded"], "missing_attempts": counts["missing_attempt"],
                               "not_applicable_attempts": counts["not_applicable"], **totals,
                               "applicability_unknown_checks": (counts["missing_attempt"] + counts["ungraded"]) * len(ids),
                               "weighted_score_graded_applicable_only":
                                   100 * totals["passed_weight"] / totals["applicable_weight"] if totals["applicable_weight"] else None,
                               "all_required_capability_pass_count": sum(c["status"] == "measured" and c["passed_checks"] == c["applicable_checks"] for c in cells.values()),
                               "all_required_capability_pass_denominator": counts["measured"],
                               "complete_world_macro": macro})
    return output, groups


def _pass_cell(row, field):
    if row is None:
        return {"status": "missing_attempt", "value": None}
    # This is an observed verified-pass indicator, not an imputed grade score.
    return {"status": "measured", "value": int(bool(row["grade"] and row["grade"][field]))}


def _paired(config, instances, index, meta, groups, comparison_allowed):
    reps, output = config["repetitions"], []
    arm_ids = [a["id"] for a in config["arms"]]
    for left, right in combinations(arm_ids, 2):
        rows = []
        metric_cells = defaultdict(dict)
        for instance in instances:
            for rep in range(reps):
                a, b = index.get((instance, rep, left)), index.get((instance, rep, right))
                common_attempts = a is not None and b is not None
                common_grades = common_attempts and a["grade"] is not None and b["grade"] is not None
                status = "measured" if common_grades else "ungraded" if common_attempts else "missing_attempt"
                if not comparison_allowed:
                    status = "input_integrity_not_verified"
                mask_equal = common_grades and sorted(c["id"] for c in a["grade"]["checks"] if c["applicable"]) == sorted(c["id"] for c in b["grade"]["checks"] if c["applicable"])
                if common_grades and not mask_equal and comparison_allowed:
                    status = "applicability_mismatch"
                item = {"instance_id": instance, **meta.get(instance, {"public_task_id": None, "scenario": None}),
                        "repetition": rep, "left_attempt_id": a["attempt_id"] if a else None,
                        "right_attempt_id": b["attempt_id"] if b else None,
                        "left_status": a["status"] if a else "missing_attempt",
                        "right_status": b["status"] if b else "missing_attempt",
                        "common_attempts": common_attempts, "common_graded": common_grades,
                        "score_comparison_status": status, "deltas": {}, "capability_deltas": {}}
                for field in SCORE_FIELDS:
                    cell = {"status": status, "value": b["grade"][field] - a["grade"][field] if status == "measured" else None}
                    metric_cells[field][(instance, rep)] = cell
                    item["deltas"][field] = cell["value"]
                for field in PASS_FIELDS:
                    aa, bb = _pass_cell(a, field), _pass_cell(b, field)
                    pass_status = "measured" if common_attempts else "missing_attempt"
                    if not comparison_allowed:
                        pass_status = "input_integrity_not_verified"
                    elif common_grades and not mask_equal:
                        pass_status = "applicability_mismatch"
                    value = bb["value"] - aa["value"] if pass_status == "measured" else None
                    metric_cells["verified_" + field][(instance, rep)] = {"status": pass_status, "value": value}
                    item["deltas"]["verified_" + field] = value
                for (layer, cap), ids in groups.items():
                    aa, bb = _cell(a, ids), _cell(b, ids)
                    if not comparison_allowed:
                        cs = "input_integrity_not_verified"
                    elif aa["status"] == bb["status"] == "not_applicable":
                        cs = "not_applicable"
                    elif aa["status"] == bb["status"] == "measured":
                        cs = "measured" if aa["applicability_mask"] == bb["applicability_mask"] else "applicability_mismatch"
                    elif not common_attempts:
                        cs = "missing_attempt"
                    elif not common_grades:
                        cs = "ungraded"
                    else:
                        cs = "applicability_mismatch"
                    cell = {"status": cs, "value": bb["value"] - aa["value"] if cs == "measured" else None}
                    metric_cells["capability:" + cap][(instance, rep)] = cell
                    item["capability_deltas"][cap] = cell
                rows.append(item)
        output.append({"pair": f"{right}_minus_{left}", "left_arm": left, "right_arm": right,
                       "delta_direction": "right minus left; scores in score points, pass indicators in proportions",
                       "planned_pairs": len(rows), "common_attempt_pairs": sum(r["common_attempts"] for r in rows),
                       "common_graded_pairs": sum(r["common_graded"] for r in rows),
                       "ungraded_pairs": sum(r["common_attempts"] and not r["common_graded"] for r in rows),
                       "missing_attempt_pairs": sum(not r["common_attempts"] for r in rows),
                       "score_comparison_statuses": dict(Counter(r["score_comparison_status"] for r in rows)),
                       "metrics": {k: _world_macro(v, instances, meta, reps) for k, v in metric_cells.items()},
                       "rows": rows})
    return output


def _attempt_summary(config, instances, index, meta):
    output, reps = [], config["repetitions"]
    for arm in config["arms"]:
        rows = [r for key, r in index.items() if key[2] == arm["id"]]
        grades = [r["grade"] for r in rows if r["grade"] is not None]
        item = {"arm": arm["id"], "label": arm["label"], "role": arm["role"],
                "system_declaration": arm.get("system"), "source_kind": arm.get("source", {}).get("kind"),
                "identity_status": "rule_diagnostic" if arm.get("source", {}).get("kind") == "builtin" else "external_adapter_or_file_identity_unverified",
                "planned_slots": len(instances) * reps, "observed_attempts": len(rows),
                "missing_attempts": len(instances) * reps - len(rows), "graded_attempts": len(grades),
                "ungraded_attempts": len(rows) - len(grades), "statuses": dict(Counter(r["status"] for r in rows)),
                "critical_failure_attempts": sum(bool(g["critical_failures"]) for g in grades),
                "critical_failure_codes": dict(Counter(c for g in grades for c in set(g["critical_failures"]))),
                "scores_graded_only": {field: mean(g[field] for g in grades) if grades else None for field in SCORE_FIELDS},
                "pass_metrics": {}}
        for field in PASS_FIELDS:
            count = sum(g[field] for g in grades)
            cells = {(i, r): _pass_cell(index.get((i, r, arm["id"])), field) for i in instances for r in range(reps)}
            item["pass_metrics"][field] = {"count": count, "all_observed_attempt_denominator": len(rows),
                                           "all_observed_attempt_rate": _ratio(count, len(rows)),
                                           "graded_only_denominator": len(grades), "graded_only_rate": _ratio(count, len(grades)),
                                           "planned_slot_confirmed_pass_rate": _ratio(count, len(instances) * reps),
                                           "complete_world_macro": _world_macro(cells, instances, meta, reps)}
        output.append(item)
    return output


def _efficiency(config, instances, index):
    rows, reps = [], config["repetitions"]
    for arm in config["arms"]:
        selected = [r for key, r in index.items() if key[2] == arm["id"]]
        for metric, (container, field) in METRICS.items():
            values = [(r.get(container) or {}).get(field) if container else r.get(field) for r in selected]
            known = [v for v in values if v is not None]
            complete = bool(values) and len(known) == len(values)
            rows.append({"arm": arm["id"], "label": arm["label"], "metric": metric,
                         "planned_slots": len(instances) * reps, "observed_attempts": len(selected),
                         "missing_attempts": len(instances) * reps - len(selected),
                         "known_attempts": len(known), "unknown_attempts": len(values) - len(known),
                         "known_subtotal": sum(known) if known else None,
                         "mean_known_only": mean(known) if known else None,
                         "complete_observed_total": sum(known) if complete else None,
                         "complete_planned_total": sum(known) if complete and len(selected) == len(instances) * reps else None,
                         "includes_failed_attempts": True,
                         "measurement_scope": "local_rule_simulator_wall_time_not_product_latency"
                             if metric.endswith("seconds") and config["purpose"] == "framework_verification"
                             else "reported_telemetry_not_independently_verified"})
    reasons = ["No verified common hardware, concurrency, warm-up and telemetry measurement protocol in campaign schema."]
    if config["purpose"] == "framework_verification":
        reasons.append("Rule diagnostics and fixed-controller CPU timing are not personal-agent product efficiency.")
    if any(r["missing_attempts"] for r in rows):
        reasons.append("Planned attempt coverage is incomplete.")
    if any(r["unknown_attempts"] for r in rows if r["metric"] in {"cost_usd", "input_tokens", "output_tokens"}):
        reasons.append("Model cost/token telemetry is incomplete; unknown values are never zero-filled.")
    return {"rows": rows, "frontier": {"status": "not_comparable", "points": [], "reasons": reasons},
            "note": "All observed attempts contribute, including failure overhead. Known-only totals do not imply a complete bill or a comparable cost per success."}


def analyse_campaign_metrics(report):
    """Return a JSON-serializable sidecar; input and original grades are untouched.

    Unknown profiles/checks, inconsistent grades and duplicate slots raise
    AnalysisInputError. Missing attempts, null grades, ledger/count mismatches and
    absent telemetry remain visible. No population inference is performed.
    """
    policy, checks, index, meta, missing, warnings = _validated(report)
    config, instances = report["config"], report["suite"]["instance_ids"]
    matrix, groups = _capability_matrix(config, instances, index, meta, checks)
    integrity = report.get("summary", {}).get("input_integrity_pass")
    binding_audit = _audit_binding(report, index, meta)
    comparison_allowed = binding_audit["status"] == "internally_consistent"
    if not comparison_allowed:
        warnings.append({"code": "input_integrity_not_verified", "declared_value": integrity})
    # Missing or contradictory ledger evidence cannot become a fair comparison.
    # Row-level descriptive counts remain visible without laundering them into
    # complete-world means using unverified grouping identifiers.
    attempt_summary = _attempt_summary(config, instances, index, meta)
    if not comparison_allowed:
        for entry in matrix:
            macro = entry["complete_world_macro"]
            macro.update(value=None, status="input_bindings_not_verified", complete_public_worlds=0, world_values=[])
        for arm in attempt_summary:
            for metric in arm["pass_metrics"].values():
                metric["complete_world_macro"].update(value=None, status="input_bindings_not_verified",
                                                       complete_public_worlds=0, world_values=[])
    mapping = [{"check_id": cid, "layer": layer, "weight": weight, "capability": cap,
                "capability_label": CAPABILITIES[cap]} for cid, layer, weight, cap in checks]
    return {"schema_version": "1.0", "analysis_version": ANALYSIS_VERSION, "mapping_version": MAPPING_VERSION,
            "campaign_id": config.get("campaign_id"), "evaluation": dict(zip(POLICY_FIELDS, policy)),
            "purpose": config["purpose"], "source_config_sha256": report.get("config_sha256"),
            "source_engine_version": report.get("engine_version"),
            "source_run_group_id": report.get("run_group_id"),
            "identity_status": "framework_diagnostics_not_product_evaluation" if config["purpose"] == "framework_verification" else "declared_product_comparison_identity_and_review_unverified",
            "claims": {"product_identity_verified": False, "human_review_verified": False,
                       "formal_gate2_pass": False, "population_inference": False,
                       "capability_construct_validated": False},
            "coverage": {"planned_instances": len(instances), "known_public_worlds": len({m["public_task_id"] for m in meta.values()}),
                         "repetitions": config["repetitions"], "arms": len(config["arms"]),
                         "planned_slots": len(instances) * config["repetitions"] * len(config["arms"]),
                         "observed_attempts": len(index), "graded_attempts": sum(r["grade"] is not None for r in index.values()),
                         "ungraded_attempts": sum(r["grade"] is None for r in index.values()),
                         "status_counts": dict(Counter(r["status"] for r in index.values())),
                         "missing_slots": missing, "unresolved_instances": [i for i in instances if i not in meta]},
            "source_quality": {"input_integrity_declared_pass": integrity, "comparison_allowed": comparison_allowed,
                               "binding_audit": binding_audit,
                               "warnings": warnings, "authentication": "Not regraded or independently authenticated; derived from supplied frozen checks and attempt records."},
            "inference": {"status": "not_estimated", "confidence_interval": None, "p_value": None,
                          "cluster_unit": "public_task_id", "independent_cluster_count": None,
                          "reason": "Repeated calls and hidden variants of the same public world are dependent; independently sampled task families and a sampling protocol are not established. Public-world counts are descriptive, not certified independent sample sizes."},
            "mapping": mapping,
            "unmeasured_capabilities": ["open_ended_reasoning", "autonomous_proactivity", "long_term_cross_session_memory", "general_personal_agent_safety"],
            "interpretation": ["Diagnostic groups reuse original checks and do not add evidence or alter original scores.",
                               "State maintenance concerns the supplied evidence snapshot; it does not establish persistent memory quality.",
                               "All-required pass and business completion remain separate from partial-credit score.",
                               "Context and downstream Task diagnostics stay separate; different score profiles are never pooled.",
                               "Complete-world means exclude a public world if any planned member/repetition lacks the metric; observed-only means and exclusions remain visible."],
            "attempt_summary": attempt_summary,
            "capability_matrix": matrix,
            "paired_comparisons": _paired(config, instances, index, meta, groups, comparison_allowed),
            "efficiency": _efficiency(config, instances, index)}


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _write_csv(path, rows):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list))
                             else "null" if value is None else value for key, value in row.items()})


def _table(rows, fields):
    def cell(value):
        if value is None:
            return "未观测 / 不适用"
        if isinstance(value, float):
            return f"{value:.4f}"
        return html.escape(str(value))
    return "<div class='scroll'><table><thead><tr>" + "".join("<th>" + html.escape(label) + "</th>" for _, label in fields) + "</tr></thead><tbody>" + "".join("<tr>" + "".join("<td>" + cell(row.get(key)) + "</td>" for key, _ in fields) + "</tr>" for row in rows) + "</tbody></table></div>"


def _html_report(analyses):
    parts = ["<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>Totem 诊断分析</title><style>body{font:16px/1.6 system-ui,sans-serif;color:#17324d;background:#f5f7fa;margin:0 auto;max-width:1360px;padding:28px}h1,h2,h3{line-height:1.3}section{background:white;border:1px solid #dbe5ee;padding:22px;margin:24px 0;border-radius:12px}.note{background:#edf5fa;padding:16px;border-left:5px solid #268597}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid #dbe5ee;padding:9px;text-align:left;vertical-align:top}th{background:#eef3f7}code{overflow-wrap:anywhere}a{color:#086c9a}.muted{color:#566b7c}summary{cursor:pointer;font-weight:600}</style><h1>Totem Benchmark · 能力与公平配对诊断</h1><p class='note'>固定原有 checks 与评分口径；Context 与下游 Task 分列。不同 profile 分区展示，不合并排名。所有结果仅描述这些合成任务；本报告不估计置信区间、显著性或产品效率前沿。</p>"]
    for n, analysis in enumerate(analyses, 1):
        coverage = analysis["coverage"]
        policy = analysis["evaluation"]
        parts.append(f"<section><h2>{n}. {html.escape(str(analysis['campaign_id']))}</h2><p><code>{html.escape(str(policy))}</code></p><p>{html.escape(analysis['identity_status'])}</p><p>计划 {coverage['planned_slots']} 槽位；已尝试 {coverage['observed_attempts']}；已判分 {coverage['graded_attempts']}；未判分 {coverage['ungraded_attempts']}；缺行 {len(coverage['missing_slots'])}。{coverage['planned_instances']} 个私有实例对应 {coverage['known_public_worlds']} 个已知公开世界；每实例 {coverage['repetitions']} 次重复。</p>")
        warnings = analysis["source_quality"]["warnings"]
        if warnings:
            parts.append("<p class='note'>输入质量提示：<code>" + html.escape(json.dumps(warnings, ensure_ascii=False)) + "</code></p>")
        if not analysis["source_quality"]["comparison_allowed"]:
            parts.append("<p class='note'>不可作公平配对比较：账本、输入哈希、冻结配置或行记录未通过内部一致性检查。仅显示行级描述统计；完整世界均值与配对差不输出。</p><details><summary>查看绑定校验问题</summary><pre>" + html.escape(json.dumps(analysis["source_quality"]["binding_audit"]["errors"], ensure_ascii=False, indent=2)) + "</pre></details>")
        summary = []
        for a in analysis["attempt_summary"]:
            summary.append({"arm": a["arm"] + " · " + a["label"], "attempts": a["observed_attempts"], "grades": a["graded_attempts"],
                            "context": a["scores_graded_only"]["context_score"], "task": a["scores_graded_only"]["task_score"],
                            "required": f"{a['pass_metrics']['passed']['count']} / {a['observed_attempts']}",
                            "business": f"{a['pass_metrics']['business_success']['count']} / {a['observed_attempts']}",
                            "critical": a["critical_failure_attempts"], "statuses": json.dumps(a["statuses"], ensure_ascii=False)})
        parts.append("<h3>完整 attempt 分母</h3>" + _table(summary, [("arm", "诊断组"), ("attempts", "尝试"), ("grades", "已判分"), ("context", "Context 仅已判分均分 / 50"), ("task", "Task 仅已判分均分 / 50"), ("required", "全部要求通过 / 所有尝试"), ("business", "业务完成 / 所有尝试"), ("critical", "关键失败尝试"), ("statuses", "状态")]))
        pairs = []
        for pair in analysis["paired_comparisons"]:
            scores = pair["metrics"]["total_score"]
            passes = pair["metrics"]["verified_passed"]
            pairs.append({"pair": pair["pair"], "support": f"{pair['common_graded_pairs']} / {pair['planned_pairs']}",
                          "worlds": f"{scores['complete_public_worlds']} / {scores['known_planned_public_worlds']}",
                          "context": pair["metrics"]["context_score"]["value"], "task": pair["metrics"]["task_score"]["value"],
                          "score": scores["value"], "raw": scores["observed_pair_or_attempt_mean"], "passed": passes["value"]})
        parts.append("<h3>同实例、同重复的公平配对</h3><p>世界等权均值先平均重复，再平均同世界变体，最后平均完整公开世界。未判分记录保留在通过率分母中，分数保持 null。通过率差使用比例单位（1.0 = 100 个百分点）。</p>" + _table(pairs, [("pair", "方向"), ("support", "共同判分 / 计划配对"), ("worlds", "完整世界 / 已知世界"), ("context", "Context Δ / 50"), ("task", "Task Δ / 50"), ("score", "世界等权 Total Δ / 100"), ("raw", "原始配对 Total 均差"), ("passed", "世界等权全部要求通过率差")]))
        caps = []
        for c in analysis["capability_matrix"]:
            if c["domain"] == "all":
                continue
            caps.append({"domain": c["domain"], "arm": c["arm"], "layer": c["layer"], "cap": c["label"],
                         "checks": f"{c['passed_checks']} / {c['applicable_checks']}",
                         "weights": f"{c['passed_weight']} / {c['applicable_weight']}",
                         "score": c["weighted_score_graded_applicable_only"],
                         "na": c["not_applicable_checks"], "unknown": c["applicability_unknown_checks"],
                         "macro": c["complete_world_macro"]["value"]})
        parts.append("<details><summary>Domain × capability：适用分母、缺失及能力项</summary><p>分组名称仅概括已有检查项，不代表经验证的通用 Agent 能力。能力百分制分数不改变原始 Context/Task 分数。</p>" + _table(caps, [("domain", "场景"), ("arm", "组"), ("layer", "层"), ("cap", "诊断项"), ("checks", "通过 / 适用检查"), ("weights", "通过 / 适用权重"), ("score", "适用权重分 / 100"), ("na", "N/A 检查"), ("unknown", "未知适用检查"), ("macro", "完整世界等权分")]) + "</details>")
        parts.append("<h3>效率观测</h3><p class='note'>frontier = not_comparable。规则控制器本地计时不代表产品延迟；未知成本与 token 不填零；失败开销保留。缺少共同硬件、并发、预热和遥测验证协议，未生成 Pareto 排名。</p><details><summary>查看所有效率观测及缺失分母</summary>" + _table(analysis["efficiency"]["rows"], [("arm", "组"), ("metric", "指标"), ("known_attempts", "已知"), ("unknown_attempts", "未知"), ("missing_attempts", "缺行"), ("known_subtotal", "已知小计"), ("complete_planned_total", "计划完整总计")]) + "</details><p class='muted'>CI / significance = not_estimated。公开世界也可能共享作者模板；本轮未建立独立抽样单位与总体抽样协议。业务完成、正确停止、部分得分分别解释。</p></section>")
    parts.append("<p>完整映射、逐配对行、排除原因及原文件 SHA-256 见同目录 analysis.json 与 CSV。</p></html>")
    return "".join(parts)


def write_analysis_bundle(input_files, output_dir):
    """Read immutable files and create a new JSON/CSV/HTML sidecar directory."""
    _require(bool(input_files), "At least one input results file is required")
    output = Path(output_dir)
    _require(not output.exists() or (output.is_dir() and not any(output.iterdir())), "Output must be a new or empty directory")
    analyses, sources = [], []
    for filename in input_files:
        path = Path(filename)
        raw = path.read_bytes()
        analysis = analyse_campaign_metrics(json.loads(raw))
        analyses.append(analysis)
        sources.append({"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
                        "campaign_id": analysis["campaign_id"], "evaluation": analysis["evaluation"]})
    bundle = {"schema_version": "1.0", "analysis_version": ANALYSIS_VERSION,
              "aggregation_policy": "Campaigns and score profiles remain separate; no pooled score or cross-profile ranking.",
              "sources": sources, "campaigns": analyses}
    output.mkdir(parents=True, exist_ok=True)
    _write_json(output / "analysis.json", bundle)
    matrices, pairs, efficiency, attempts = [], [], [], []
    for campaign_index, analysis in enumerate(analyses, 1):
        prefix = {"campaign_index": campaign_index, "campaign_id": analysis["campaign_id"], **analysis["evaluation"]}
        matrices.extend({**prefix, **{k: v for k, v in row.items() if k != "complete_world_macro"},
                         "complete_world_macro_score": row["complete_world_macro"]["value"],
                         "complete_public_worlds": row["complete_world_macro"]["complete_public_worlds"],
                         "known_planned_public_worlds": row["complete_world_macro"]["known_planned_public_worlds"],
                         "excluded_incomplete_worlds": row["complete_world_macro"]["excluded_incomplete_worlds"]}
                        for row in analysis["capability_matrix"])
        attempts.extend({**prefix, **row} for row in analysis["attempt_summary"])
        efficiency.extend({**prefix, **row} for row in analysis["efficiency"]["rows"])
        for pair in analysis["paired_comparisons"]:
            pairs.extend({**prefix, "pair": pair["pair"], **{k: v for k, v in row.items() if k != "deltas"},
                          **{"delta_" + k: v for k, v in row["deltas"].items()}} for row in pair["rows"])
    for name, rows in (("capability_matrix", matrices), ("paired_attempts", pairs), ("efficiency", efficiency), ("attempt_summary", attempts)):
        _write_csv(output / (name + ".csv"), rows)
    (output / "report.html").write_text(_html_report(analyses), encoding="utf-8")
    manifest = {"schema_version": "1.0", "sources": sources,
                "sha256_scope": "exact artifact bytes; excludes this manifest",
                "artifacts": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.iterdir()) if p.is_file()}}
    _write_json(output / "manifest.json", manifest)
    return bundle


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True, help="Frozen campaign results.json (repeatable; never pooled)")
    parser.add_argument("--output-dir", type=Path, required=True, help="New or empty sidecar output directory")
    args = parser.parse_args(argv)
    try:
        bundle = write_analysis_bundle(args.input, args.output_dir)
    except (AnalysisInputError, OSError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    print(json.dumps({"output_dir": str(args.output_dir), "campaigns": len(bundle["campaigns"]),
                      "observed_attempts": sum(a["coverage"]["observed_attempts"] for a in bundle["campaigns"]),
                      "pooled_scores": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
