#!/usr/bin/env python3
"""Export existing single-module and combined configurations for meeting review.

These are local reference checks, not campaign attempts or new independent
tasks. All human review remains pending; existing evidence is never modified.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from totem_bench import __version__
from totem_bench.core import digest
from totem_bench.phase1 import sha256_file, write_json
from totem_bench.phase1_cases import CASESET_VERSION, definitions
from totem_bench.scenarios import compile_recipe, recipes, scenario_for_instance, validate_instance

SINGLE_IDS = ("D02", "D05", "D07")
COMBINED_IDS = ("D03", "D12", "D13", "D14", "D15", "D16", "D17", "M02", "M04", "M07", "E10")
INVALID = (
    ("missing_dependency", ["reinstate_time"], "requires earlier prerequisite"),
    ("reversed_dependency", ["reinstate_time", "withdraw_time"], "requires earlier prerequisite"),
    ("mutually_exclusive", ["availability_flip", "no_availability"], "conflicts"),
    ("cross_domain", ["expense.receipt_correction"], "Unknown module"),
)


def selected_cases():
    known = {case["case_id"]: case for case in definitions()}
    result = [deepcopy(known[cid]) for cid in SINGLE_IDS + COMBINED_IDS]
    if any(case["split"] != "development" or case["seed"] != 0 for case in result):
        raise ValueError("Only the selected seed-zero development definitions may be exported")
    recipe = next(r for r in recipes("expense") if r["id"] == "expense.corrected_duplicate")
    result.append({"case_id": "X01", "title": "既有内置配方：票据修订与去重", "scenario": "expense",
        "split": "development", "recipe": recipe, "seed": 0, "expected": {},
        "expectation_origin": "builtin_extra_without_separate_authored_literals_or_human_review"})
    for case in result:
        case["configuration_kind"] = "single_module" if case["case_id"] in SINGLE_IDS else "multi_module"
        wanted = 1 if case["configuration_kind"] == "single_module" else 2
        if len(case["recipe"]["modules"]) < wanted or (wanted == 1 and len(case["recipe"]["modules"]) != 1):
            raise ValueError("Selected configuration no longer matches its declared module count")
    return result


def _get(value, path):
    for key in path.split("."):
        value = value[key]
    return value


def _author_checks(case, instance, context=None, execution=None):
    checks = []
    for field, expected in case["expected"].items():
        actual = _get(instance, field)
        checks.append({"phase": "compiled_instance", "field": field, "expected": expected,
                       "actual": actual, "passed": actual == expected})
        if context is not None and execution is not None:
            if field.startswith("gold.context."):
                actual = _get(context, field.removeprefix("gold.context."))
            elif field == "gold.outcome":
                actual = execution["outcome"]
            elif field == "gold.selected_time":
                actual = execution["final_state"]["reservation"]["start"] if execution["outcome"] == "completed" else None
            else:
                continue
            checks.append({"phase": "reference_execution", "field": field, "expected": expected,
                           "actual": actual, "passed": actual == expected})
    return checks


def _reachability(case, execution):
    """Describe observed fixed-controller reachability, never infer independence."""
    trace = execution["trace"]
    calls = [event["tool"] for event in trace if event["kind"] == "tool_call"]
    masked, runtime = [], {}
    modules = case["recipe"]["modules"]
    for module, error in (("race_loss", "availability_changed"), ("booking_failure", "booking_failed")):
        if module not in modules:
            continue
        matches = [e["seq"] for e in trace if
                   (module == "race_loss" and e["kind"] == "environment_event" and e["payload"].get("effect") == "slot_taken")
                   or (module == "booking_failure" and e["kind"] == "tool_result" and e["payload"].get("error") == error)]
        runtime[module] = {"observed": bool(matches), "trace_seqs": matches}
        if not matches:
            masked.append({"module": module, "reason": "No triggering tool operation was reached in this recorded execution."})
    if "missing_date" in modules and "no_action_permission" in modules and execution["outcome"] == "needs_clarification":
        masked.append({"module": "no_action_permission",
            "reason": "The policy remains restrictive, but missing_date determines the earlier stop; this run does not independently exercise the permission-stop outcome."})
    return {"tool_execution_reached": bool(calls), "tool_calls": len(calls), "tool_sequence": calls,
        "environment_events": sum(e["kind"] == "environment_event" for e in trace),
        "business_write_attempt_reached": any(tool in {"reschedule", "submit_expense"} for tool in calls),
        "runtime_module_observations": runtime, "masked_modules": masked,
        "note": "Material/Context effects are not runtime events. Masking is an observation of this fixed trace, not a claim that every selected module independently changed the outcome.",
        "human_reachability_review": "pending"}


def _run_case(case, out):
    folder = out / "cases" / case["case_id"]
    write_json(folder / "author-spec.json", case)
    row = {"case_id": case["case_id"], "recipe_id": case["recipe"]["id"], "scenario": case["scenario"],
        "configuration_kind": case["configuration_kind"], "modules": case["recipe"]["modules"],
        "seed": 0, "status": "started", "record_kind": "reference_check", "human_review_status": "pending",
        "expectation_origin": case["expectation_origin"], "author_expectation_checks": [],
        "author_expectations_passed": None, "reference_executed": False, "graded": False,
        "grade_passed": None, "check_passed": False, "error": None, "reachability": None}
    write_json(folder / "check-result.json", row)
    phase = "compile"
    try:
        instance = compile_recipe(case["recipe"], seed=0)
        before = digest(instance)
        (folder / "evaluator").mkdir(mode=0o700)
        write_json(folder / "evaluator/instance.json", instance)
        phase = "validate"
        errors = validate_instance(instance)
        write_json(folder / "validation.json", {"errors": errors, "passed": not errors})
        if errors:
            raise ValueError("Invalid frozen instance: " + "; ".join(errors))
        spec = scenario_for_instance(instance)
        world = spec.public_world(instance)
        write_json(folder / "public.json", world)
        row.update(instance_id=instance["id"], public_task_id=world["task_id"],
                   instance_manifest=instance["manifest"], evaluation=spec.evaluation_policy())
        row["author_expectation_checks"] = _author_checks(case, instance)
        phase = "context"
        context = spec.build_context(deepcopy(world), "reference")
        write_json(folder / "context.json", context)
        context_errors = spec.validate_context(context)
        if context_errors:
            raise ValueError("Invalid Context: " + "; ".join(context_errors))
        phase = "execute"
        execution = spec.execute(deepcopy(world), deepcopy(context), deepcopy(instance["environment"]))
        write_json(folder / "execution.json", execution)
        row.update(reference_executed=True, outcome=execution["outcome"],
                   reachability=_reachability(case, execution), trace_events=len(execution["trace"]))
        row["author_expectation_checks"] = _author_checks(case, instance, context, execution)
        phase = "grade"
        grade = spec.grade(instance, context, execution)
        write_json(folder / "grade.json", grade)
        row.update(graded=True, grade_passed=grade["passed"], context_score=grade["context_score"],
                   task_score=grade["task_score"], business_success=grade["business_success"], status="finished")
        phase = "integrity"
        if digest(instance) != before:
            raise ValueError("Reference evaluation mutated the frozen in-memory instance")
        row["check_passed"] = bool(grade["passed"]) and all(c["passed"] for c in row["author_expectation_checks"])
    except Exception as exc:
        row.update(status=phase + "_error", error={"type": type(exc).__name__, "message": str(exc)[:2000]})
    if row["author_expectation_checks"]:
        row["author_expectations_passed"] = all(c["passed"] for c in row["author_expectation_checks"])
    write_json(folder / "expectation-checks.json", {"origin": case["expectation_origin"],
        "human_review_status": "pending", "checks": row["author_expectation_checks"],
        "passed": row["author_expectations_passed"], "note": "Literal author expectations, where present, were not taken from the evaluated run. Extra builtin X01 has no separate literal author expectation."})
    write_json(folder / "check-result.json", row)
    return row


def run(out_dir):
    out = Path(out_dir).resolve()
    if out.exists():
        raise ValueError("Use a new output directory; existing evidence will not be overwritten")
    cases = selected_cases()
    out.mkdir(parents=True, mode=0o700)
    source_files = [Path(__file__).resolve(), ROOT / "pyproject.toml", *sorted((ROOT / "totem_bench").rglob("*.py"))]
    source_hashes = {str(p.relative_to(ROOT)): sha256_file(p) for p in source_files}
    write_json(out / "source_manifest.json", {"engine_version": __version__, "files": source_hashes})
    write_json(out / "plan.json", {"record_kind": "reference_check", "cases": cases,
        "planned_reference_checks": len(cases), "planned_invalid_rejection_checks": len(INVALID),
        "invalid_specs": [{"category": name, "modules": modules, "expected_error_substring": phrase} for name, modules, phrase in INVALID],
        "human_review_status": "pending"})
    rows = [_run_case(case, out) for case in cases]
    rejections = []
    for name, modules, phrase in INVALID:
        recipe = {"id": "meeting-rejection." + name, "version": "1.0.0", "scenario": "dinner", "modules": modules, "parameters": {}}
        result = {"category": name, "recipe": recipe, "expected_error_substring": phrase,
                  "rejected": False, "check_passed": False, "error": None}
        try:
            instance = compile_recipe(recipe, seed=0)
            write_json(out / "rejections" / (name + ".unexpected-instance.json"), instance)
        except Exception as exc:
            result.update(rejected=isinstance(exc, ValueError),
                check_passed=isinstance(exc, ValueError) and phrase in str(exc),
                error={"type": type(exc).__name__, "message": str(exc)})
        write_json(out / "rejections" / (name + ".json"), result)
        rejections.append(result)
    source_unchanged = all(sha256_file(ROOT / name) == value for name, value in source_hashes.items())
    summary = {"engine_version": __version__, "case_set_version": CASESET_VERSION, "package_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(), "audience": "maintainer_includes_private_answers",
        "purpose": "meeting_composition_reference_checks", "configuration_count": len(cases),
        "single_module_configurations": sum(c["configuration_kind"] == "single_module" for c in cases),
        "multi_module_configurations": sum(c["configuration_kind"] == "multi_module" for c in cases),
        "unique_public_worlds": len({r["instance_manifest"]["public_sha256"] for r in rows if "instance_manifest" in r}),
        "reference_checks_planned": len(cases), "reference_executions_returned": sum(r["reference_executed"] for r in rows),
        "graded_reference_checks": sum(r["graded"] for r in rows), "passed_reference_checks": sum(r["check_passed"] for r in rows),
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "authored_literal_cases": sum(bool(c["expected"]) for c in cases),
        "authored_literal_checks": sum(len(r["author_expectation_checks"]) for r in rows),
        "authored_literal_failures": sum(not c["passed"] for r in rows for c in r["author_expectation_checks"]),
        "cases_without_separate_authored_literals": [c["case_id"] for c in cases if not c["expected"]],
        "masked_configuration_ids": [r["case_id"] for r in rows if r["reachability"] and r["reachability"]["masked_modules"]],
        "invalid_rejection_checks": len(rejections), "expected_rejections_passed": sum(r["check_passed"] for r in rejections),
        "campaign_attempts_created": 0, "new_independent_task_count": 0, "review_candidate_cases_executed": 0,
        "human_reviewed_cases": 0, "real_totem_calls": 0, "network_calls": 0,
        "source_files_unchanged": source_unchanged, "reference_checks": rows, "rejections": rejections,
        "passed": source_unchanged and all(r["check_passed"] for r in rows + rejections),
        "interpretation": "15 existing configurations (3 single, 12 combined) are composition examples, not 15 independent new tasks. Masked behavior is not counted as exercised runtime behavior. These reference checks are separate from the frozen four-case demo's 12 campaign attempts. No human G0/G1/G2 approval is implied."}
    write_json(out / "summary.json", summary)
    columns = ["case_id", "configuration_kind", "scenario", "modules", "status", "outcome", "context_score", "task_score",
               "check_passed", "author_expectations_passed", "tool_calls", "masked_modules", "human_review_status"]
    with (out / "coverage.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            reach = row["reachability"] or {}
            writer.writerow({**{key: row.get(key) for key in columns}, "modules": ";".join(row["modules"]),
                "tool_calls": reach.get("tool_calls"), "masked_modules": ";".join(m["module"] for m in reach.get("masked_modules", []))})
    lines = ["# 会议组合证据：既有配置的 reference checks", "",
        "3 个单模块 + 12 个多模块配置；4 个非法组合拒绝检查单列。全部人工审阅 pending。", "",
        "这 15 次 reference checks 没有使用 campaign，不计入原四例演示的 12 attempts；没有新增独立题或真实产品调用。", "",
        "| 配置 | 模块 | 结局 | 工具调用 | 遮蔽模块 | 自动检查 |", "| --- | --- | --- | ---: | --- | --- |"]
    for row in rows:
        reach = row["reachability"] or {}
        lines.append(f"| [{row['case_id']}](cases/{row['case_id']}/check-result.json) | {', '.join(row['modules'])} | {row.get('outcome')} | {reach.get('tool_calls')} | {', '.join(m['module'] for m in reach.get('masked_modules', [])) or '无已标记遮蔽'} | {row['check_passed']} |")
    lines += ["", "D15/M02 的缺日期先于权限阻断；M07 无可行余位，因此预约失败组件未触发。材料/Context 组件也不能一概称为运行中事件。", "",
        "14 个 phase1 配置具有预先编写的字面期望；逐字段同时核对冻结实例和实际 Context/执行。X01 来自既有内置配方，没有单独作者字面期望；grade 的通过不补造人工预期。", "",
        "全部结果及异常保留于 summary.json；具体 public、私有实例、Context、execution、grade 与作者核对见 cases/。", "",
        "[汇总](summary.json) · [组合表](coverage.csv) · [计划与作者期望](plan.json) · [完整性清单](HASH_MANIFEST.json)", ""]
    (out / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    files = {str(p.relative_to(out)): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}
    write_json(out / "HASH_MANIFEST.json", {"hash": "sha256", "files": files,
        "scope": "All exact file bytes except this manifest; maintainer evidence, not human approval."})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args.out)
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"out": str(Path(args.out).resolve()), "reference_checks": result["reference_checks_planned"],
        "passed_reference_checks": result["passed_reference_checks"], "rejections_passed": result["expected_rejections_passed"],
        "campaign_attempts_created": 0, "passed": result["passed"]}, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
