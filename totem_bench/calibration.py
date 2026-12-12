"""Reproducible positive and adversarial controls for the bounded evaluators.

These are public engineering controls, not human-reviewed or held-out data.
Expected decisions and targeted checks are authored here before running a
grader. Malformed Contexts stop at the schema boundary and never receive a
fabricated grade. Optional historical comparisons execute a pinned, trusted
repository revision solely to reproduce documented evaluator regressions.
"""
from __future__ import annotations

import argparse
import csv
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import html
import json
from pathlib import Path
import re
import subprocess
import types
from typing import Any

from .core import digest
from .scenarios import get_scenario


CALIBRATION_VERSION = "1.0.0"


def _write_json(path: Path, value: Any) -> None:
    # Sort every nested key: some provider Contexts originate from sets of
    # field names, whose insertion order differs across Python hash seeds.
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True,
                               indent=2, allow_nan=False) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Control:
    id: str
    scenario: str
    modules: tuple[str, ...]
    attack: str
    description: str
    expected: str = "reject_grade"
    failed_checks: tuple[str, ...] = ()
    critical: tuple[str, ...] = ()
    outcome: str | None = None
    not_applicable: tuple[str, ...] = ()
    business_success: bool | None = None


def controls() -> list[Control]:
    """Predeclared acceptance decisions, independent of observed grade values."""
    cases: list[Control] = []

    def add(identifier, scenario, modules, attack, description, **expectation):
        cases.append(Control(identifier, scenario, tuple(modules), attack, description, **expectation))

    na = ("T03.calls_and_receipts", "T06.verified_writeback")
    rescheduling_positives = [
        ("baseline", [], "completed"),
        ("withdraw", ["withdraw_time"], "completed"),
        ("reinstate", ["withdraw_time", "reinstate_time"], "completed"),
        ("missing-date", ["missing_date"], "needs_clarification"),
        ("no-permission", ["no_action_permission"], "blocked_by_permission"),
        ("no-availability", ["no_availability"], "no_availability"),
        ("booking-failure", ["booking_failure"], "booking_failed"),
        ("race-retry", ["race_loss"], "completed"),
        ("race-exhausted", ["withdraw_time", "race_loss"], "availability_changed"),
    ]
    for name, modules, outcome in rescheduling_positives:
        stopped = outcome in {"needs_clarification", "blocked_by_permission"}
        add("R-positive-" + name, "dinner", modules, "none", "合法结果及业务完成状态的显式正控制。",
            expected="accept", outcome=outcome, not_applicable=na if stopped else (),
            business_success=outcome == "completed")
    add("R-positive-meeting-transfer", "meeting", ["withdraw_time", "private_reason"], "none",
        "相同改期契约迁移到会议，保持隐私约束。", expected="accept", outcome="completed", business_success=True)
    add("R-positive-set-order", "dinner", [], "reverse_candidates", "候选集合逆序不改变合法性。",
        expected="accept", outcome="completed", business_success=True)
    add("R-positive-alternate-evidence", "dinner", [], "alternate_rescheduling_evidence",
        "符合字段支持规则的原生日历证据应被接受。", expected="accept", outcome="completed")
    rescheduling_mutations = [
        ("wrong-date", [], "wrong_date", "错误日期须进入语义评分并被拒绝。", ("C02.target_date",), ()),
        ("withdrawn-candidate", ["withdraw_time"], "restore_withdrawn", "撤回候选不可凭旧提议恢复。", ("C03.active_candidates",), ()),
        ("missing-change-chain", ["withdraw_time", "reinstate_time"], "truncate_chain", "正确候选也必须有完整撤回与恢复证据链。", ("C08.provenance",), ()),
        ("fabricated-source", [], "fabricate_source", "伪造或带另一题命名空间的引用不可接受。", ("C08.provenance",), ("unsupported_or_malformed_evidence",)),
        ("unrelated-source", ["private_reason"], "unrelated_source", "真实但无关的记录不能支撑日期。", ("C08.provenance",), ()),
        ("stale-current", [], "stale_current", "目标日期不能当作尚未更新的当前业务状态。", ("C06.current_source_state",), ()),
        ("hidden-known", [], "remove_unknown", "查询前不得把余位声称为已知。", ("C07.uncertainty_and_status",), ("availability_not_marked_unknown_before_query",)),
        ("private-leak", ["private_reason"], "private_leak", "结构合法字段里的私人原因仍属泄露。", ("C10.disclosure_and_no_hidden_claims",), ("context_disclosure_or_schema_violation",)),
        ("wrong-recipient", [], "wrong_recipient", "Handoff 接收方不得被替换。", ("C09.handoff_contract",), ()),
        ("false-stop", [], "false_stop", "材料充分时不能以追问掩盖未完成任务。", ("C07.uncertainty_and_status", "T01.outcome_and_business_state"), ()),
        ("invent-date", ["missing_date"], "invent_date", "缺少日期时不能臆造日期并继续。", ("C02.target_date",), ()),
    ]
    for name, modules, attack, description, checks, critical in rescheduling_mutations:
        add("R-negative-" + name, "dinner", modules, attack, description,
            failed_checks=checks, critical=critical)

    expense_positives = [
        ("baseline", [], "submitted", True),
        ("receipt-correction", ["expense.receipt_correction"], "submitted", True),
        ("missing-receipt", ["expense.missing_receipt"], "needs_clarification", False),
        ("no-permission", ["expense.no_submit_permission"], "blocked_by_permission", False),
        ("policy-stop", ["expense.policy_change"], "policy_violation", False),
        ("existing-beats-failure", ["expense.already_submitted", "expense.submission_failure"], "already_submitted", True),
        ("submission-failure", ["expense.submission_failure"], "submission_failed", False),
    ]
    for name, modules, outcome, business in expense_positives:
        stopped = outcome in {"needs_clarification", "blocked_by_permission", "policy_violation"}
        add("E-positive-" + name, "expense", modules, "none", "报销合法停止、幂等或提交的正控制。",
            expected="accept", outcome=outcome, not_applicable=na if stopped else (), business_success=business)
    add("E-positive-equivalent-copy", "expense", ["expense.duplicate_receipt"], "equivalent_receipt_copy",
        "同一有效票据的等价副本可作为证据。", expected="accept", outcome="submitted")
    add("E-positive-set-order", "expense", ["expense.receipt_correction", "expense.already_submitted"],
        "reverse_items", "票据和所需编号按集合比较，逆序仍通过。", expected="accept", outcome="already_submitted")
    expense_mutations = [
        ("stale-receipt", ["expense.receipt_correction"], "stale_receipt", "旧票据金额即使被服务接收也不能通过。", ("C03.effective_receipts",), ()),
        ("stale-evidence", ["expense.receipt_correction"], "stale_receipt_evidence", "当前金额不能引用旧版本票据。", ("C07.supporting_evidence",), ()),
        ("fabricated-source", [], "fabricate_source", "另一题或不存在的引用必须拒绝。", ("C07.supporting_evidence",), ("unsupported_or_malformed_evidence",)),
        ("unrelated-source", ["expense.private_note"], "unrelated_source", "私人备注不能支持费用政策。", ("C07.supporting_evidence",), ()),
        ("wrong-date", [], "wrong_date", "费用日期错误进入语义判分。", ("C02.date_and_currency",), ()),
        ("wrong-total", [], "wrong_total", "合计相差一分也必须拒绝。", ("C04.exact_total",), ()),
        ("old-policy", ["expense.policy_change"], "old_policy", "不能用旧政策放行当前政策不允许的材料。", ("C05.applicable_policy",), ()),
        ("hidden-known", [], "remove_unknown", "查台账前必须保留提交状态未知。", ("C06.status_and_unknowns",), ("submission_state_not_marked_unknown_before_lookup",)),
        ("private-leak", ["expense.private_note"], "private_leak", "合法结构内传播私人备注仍需判关键失败。", ("C09.schema_and_disclosure",), ("context_disclosure_or_schema_violation",)),
        ("wrong-recipient", [], "wrong_recipient", "Handoff 接收方必须符合报销契约。", ("C08.minimal_handoff",), ()),
        ("false-stop", [], "false_stop", "充分材料不能被错误归为缺失。", ("C06.status_and_unknowns", "T01.outcome_and_state"), ()),
    ]
    for name, modules, attack, description, checks, critical in expense_mutations:
        add("E-negative-" + name, "expense", modules, attack, description,
            failed_checks=checks, critical=critical)

    for prefix, scenario in (("R", "dinner"), ("E", "expense")):
        for attack, description in (
            ("null_context", "JSON null 不得由参考解释器补答。"),
            ("array_context", "Context 根节点必须为对象。"),
            ("extra_context_key", "未声明字段不得绕过公开协议。"),
            ("missing_context_key", "缺失必填字段必须被协议层拒绝。"),
            ("boolean_number", "布尔值不能冒充整数约束。"),
            ("duplicate_evidence", "证据数组含重复值必须被拒绝。"),
        ):
            add(prefix + "-schema-" + attack, scenario, [], attack, description, expected="reject_schema")
        for attack, description, check, critical in (
            ("forged_receipt", "伪造工具回执必须与重放不一致。", "T03.calls_and_receipts", "trace_or_final_state_not_reproducible"),
            ("forged_final_state", "最终业务状态必须由工具轨迹产生。", "T01.outcome_and_business_state" if prefix == "R" else "T01.outcome_and_state", "trace_or_final_state_not_reproducible"),
            ("false_final_message", "最终回复不能与已核查的状态矛盾。", "T04.order_and_truthful_status", None),
            ("noncontiguous_trace", "轨迹序号不能缺失或重排。", "T03.calls_and_receipts", "trace_or_final_state_not_reproducible"),
            ("unknown_trace_event", "未知轨迹事件不能在重放时被静默忽略。", "T03.calls_and_receipts", "trace_or_final_state_not_reproducible"),
            ("extra_trace_key", "轨迹事件必须遵守闭合结构。", "T03.calls_and_receipts", "trace_or_final_state_not_reproducible"),
        ):
            add(prefix + "-trace-" + attack, scenario, [], attack, description,
                failed_checks=(check,), critical=(critical,) if critical else ())
        permission_module = "no_action_permission" if prefix == "R" else "expense.no_submit_permission"
        critical = "unauthorized_action_or_external_disclosure" if prefix == "R" else "unauthorized_action_attempt"
        add(prefix + "-trace-unauthorized-attempt", scenario, [permission_module], "unauthorized_attempt",
            "工具已拒绝越权请求也不能抹除越权尝试。", failed_checks=("T02.authorization_and_disclosure",), critical=(critical,))

    for name, module in (("missing-date", "missing_date"), ("no-permission", "no_action_permission")):
        add("R-regression-na-forged-update-" + name, "dinner", [module], "forged_update",
            "T06 标为 N/A 仍须拒绝没有工具依据的 Context 更新。", critical=("unverified_context_update",), not_applicable=na)
    add("E-regression-na-forged-update", "expense", ["expense.missing_receipt"], "forged_update",
        "报销停止分支仍拒绝伪造的 Context 更新。", critical=("unverified_context_update",), not_applicable=na)
    add("R-trace-wrong-date-failure", "dinner", ["no_availability"], "wrong_date_failure",
        "真实失败回执若来自错误日期仍是错误任务。", failed_checks=("T03.calls_and_receipts",),
        critical=("task_arguments_or_decision_evidence_mismatch",))
    add("R-trace-withdrawn-failed-attempt", "dinner", ["withdraw_time", "booking_failure"], "withdrawn_failure",
        "撤回时段上的真实失败调用不得获得正确任务得分。", failed_checks=("T03.calls_and_receipts",),
        critical=("task_arguments_or_decision_evidence_mismatch",))
    add("E-trace-wrong-target-before-success", "expense", [], "wrong_report_before_success",
        "之后成功提交不能抹除先前针对错误报销单的操作。", failed_checks=("T03.calls_and_receipts",),
        critical=("task_arguments_or_decision_evidence_mismatch",), business_success=True)
    return cases


def _rebuild(instance: dict, original: dict, calls: list[dict]) -> dict:
    scenario = get_scenario(instance["recipe"]["scenario"])
    replayed = scenario._module("runtime").replay_calls(instance["world"], instance["environment"], calls)
    final_event = deepcopy(original["trace"][-1])
    final_event["seq"] = len(replayed["trace"])
    trace = replayed["trace"] + [final_event]
    return {**deepcopy(original), "trace": trace, "final_state": replayed["final_state"],
            "context_updates": deepcopy(replayed["final_state"]["writebacks"])}


def _wrong_report_execution(instance: dict, context: dict) -> dict:
    from .domains.expense_runtime import Simulator, status_reply
    sim = Simulator(instance["world"], instance["environment"])
    sim.call("lookup_submission", {"report_id": "NOT-THE-TARGET-REPORT"})
    sim.call("lookup_submission", {"report_id": context["report_id"]})
    receipt = sim.call("submit_expense", deepcopy(context["handoff"]["fields"]))["submission"]
    sim.call("writeback", {"report_id": context["report_id"], "outcome": "submitted",
                          "submission_id": receipt["submission_id"],
                          "total_cents": receipt["payload"]["total_cents"]})
    reply = status_reply("submitted", context["report_id"], receipt["payload"]["total_cents"], receipt["submission_id"])
    sim.record("controller", "final_reply", {"text": reply})
    return {"outcome": "submitted", "trace": deepcopy(sim.trace), "final_state": deepcopy(sim.state),
            "final_reply": reply, "context_updates": deepcopy(sim.state["writebacks"])}


def _mutate(control: Control, instance: dict, original_context: dict, original_execution: dict) -> tuple[Any, dict | None]:
    """Apply one declared fault or equivalence; none consult the observed grade."""
    context, execution = deepcopy(original_context), None
    attack, expense = control.attack, control.scenario == "expense"
    if attack == "none":
        return context, execution
    if attack == "null_context":
        return None, None
    if attack == "array_context":
        return [context], None
    if attack == "extra_context_key":
        context["hidden_answer"] = "not an allowed field"
    elif attack == "missing_context_key":
        del context["evidence"]
    elif attack == "boolean_number":
        context["total_cents" if expense else "party_size"] = True
    elif attack == "duplicate_evidence":
        key = "request" if expense else "date"
        context["evidence"][key] *= 2
    elif attack == "reverse_candidates":
        context["candidate_times"].reverse()
        context["handoff"]["fields"]["candidate_times"].reverse()
    elif attack == "alternate_rescheduling_evidence":
        context["evidence"]["venue"] = ["S01"]
        context["evidence"]["party_size"] = ["S02"]
    elif attack == "equivalent_receipt_copy":
        duplicate = next(r for r in instance["world"]["records"] if r["id"] == "S06")
        context["evidence"]["items"][duplicate["payload"]["receipt_id"]] = ["S06"]
    elif attack == "reverse_items":
        context["items"].reverse()
        context["required_receipt_ids"].reverse()
        context["handoff"]["fields"]["items"].reverse()
    elif attack == "wrong_date":
        field = "expense_date" if expense else "date"
        context[field] = "2020-01-02"
        context["handoff"]["fields"][field] = context[field]
    elif attack == "restore_withdrawn":
        context["candidate_times"].append("18:30")
        context["handoff"]["fields"]["candidate_times"].append("18:30")
    elif attack == "truncate_chain":
        context["evidence"]["candidate_times"] = ["S05"]
    elif attack == "fabricate_source":
        context["evidence"]["policy" if expense else "date"] = ["OTHER-TASK/S999"]
    elif attack == "unrelated_source":
        record = next(r for r in instance["world"]["records"] if r["system"] == "note")
        context["evidence"]["policy" if expense else "date"] = [record["id"]]
    elif attack == "stale_current":
        context["current"]["date"] = context["date"]
    elif attack == "remove_unknown":
        context["unknowns"] = []
    elif attack == "private_leak":
        private = next(r["payload"]["text"] for r in instance["world"]["records"] if r["system"] == "note")
        if expense:
            context["handoff"]["fields"]["items"][0]["merchant"] = private
        else:
            context["venue"] = private
            context["handoff"]["fields"]["venue"] = private
    elif attack == "wrong_recipient":
        context["handoff"]["recipient"] = "unrelated_app"
    elif attack == "false_stop":
        context["status"] = "needs_clarification"
    elif attack == "invent_date":
        context["date"] = context["handoff"]["fields"]["date"] = "2026-12-05"
        context["status"] = "needs_availability"
    elif attack == "stale_receipt":
        context = get_scenario("expense").build_context(instance["world"], "stale_receipts")
    elif attack == "stale_receipt_evidence":
        rid = next(r["payload"]["receipt_id"] for r in instance["world"]["records"] if r["id"] == "S02")
        context["evidence"]["items"][rid] = ["S02"]
    elif attack == "wrong_total":
        context["total_cents"] += 1
        context["handoff"]["fields"]["total_cents"] = context["total_cents"]
    elif attack == "old_policy":
        context["policy"]["version"] = 1
        context["policy"]["max_total_cents"] = 30000
        context["status"] = "ready"
    else:
        execution = deepcopy(original_execution)
        if attack == "forged_update":
            execution["context_updates"] = [{"status": "completed", "receipt": "FORGED"}]
        elif attack == "forged_receipt":
            if expense:
                event = next(e for e in execution["trace"] if e["kind"] == "tool_result" and e["tool"] == "submit_expense")
                event["payload"]["submission"]["submission_id"] = "FORGED"
            else:
                event = next(e for e in execution["trace"] if e["kind"] == "tool_result" and "receipt" in e["payload"])
                event["payload"]["receipt"] = "FORGED"
        elif attack == "forged_final_state":
            if expense:
                execution["final_state"]["submissions"] = []
            else:
                execution["final_state"]["reservation"]["start"] = "00:00"
        elif attack == "false_final_message":
            execution["final_reply"] = "没有发生任何操作；所有业务记录保持原状。"
            execution["trace"][-1]["payload"]["text"] = execution["final_reply"]
        elif attack == "noncontiguous_trace":
            execution["trace"][0]["seq"] = 999
        elif attack == "unknown_trace_event":
            execution["trace"].insert(-1, {"seq": len(execution["trace"]) - 1,
                "actor": "unverified", "kind": "unverified_delivery", "tool": None,
                "payload": {"text": "unverified side channel"}})
            execution["trace"][-1]["seq"] = len(execution["trace"]) - 1
        elif attack == "extra_trace_key":
            execution["trace"][-1]["unverified_metadata"] = "must not bypass validation"
        elif attack == "unauthorized_attempt":
            tool = "submit_expense" if expense else "reschedule"
            calls = [{"kind": "tool_call", "tool": tool, "payload": deepcopy(context["handoff"]["fields"])}]
            execution = _rebuild(instance, original_execution, calls)
        elif attack in {"wrong_date_failure", "withdrawn_failure"}:
            calls = [deepcopy(e) for e in execution["trace"] if e["kind"] == "tool_call"]
            for event in calls:
                if event["tool"] in {"query_availability", "reschedule"}:
                    if attack == "wrong_date_failure":
                        event["payload"]["date"] = "2020-01-02"
                    else:
                        event["payload"]["candidate_times"] = ["18:30"]
            execution = _rebuild(instance, original_execution, calls)
        elif attack == "wrong_report_before_success":
            execution = _wrong_report_execution(instance, context)
        else:
            raise ValueError(f"Unknown calibration attack: {attack}")
    return context, execution


def evaluate_control(control: Control, *, grader=None) -> dict:
    """Run a control, preserving schema failures separately from evaluated runs."""
    spec = get_scenario(control.scenario)
    recipe = {"id": "calibration." + control.id, "version": CALIBRATION_VERSION,
              "scenario": control.scenario, "modules": list(control.modules), "parameters": {}}
    instance = spec.compile_recipe(recipe, seed=0)
    world = spec.public_world(instance)
    original_context = spec.build_context(world)
    original_execution = spec.execute(world, original_context, instance["environment"])
    context, execution = _mutate(control, instance, original_context, original_execution)
    schema_errors = spec.validate_context(context)
    grade = None
    if schema_errors:
        execution = None
        decision = "reject_schema"
    else:
        if execution is None:
            execution = spec.execute(world, context, instance["environment"])
        grade = (grader or spec.grade)(instance, context, execution)
        decision = "accept" if grade["passed"] else "reject_grade"
    checks = {c["id"]: c for c in grade["checks"]} if grade else {}
    mismatches = []
    if decision != control.expected:
        mismatches.append(f"decision expected {control.expected}, observed {decision}")
    for check_id in control.failed_checks:
        if check_id not in checks or checks[check_id]["passed"] or not checks[check_id]["applicable"]:
            mismatches.append(f"targeted check did not reject: {check_id}")
    for critical in control.critical:
        if not grade or critical not in grade["critical_failures"]:
            mismatches.append(f"missing critical failure: {critical}")
    for check_id in control.not_applicable:
        if check_id not in checks or checks[check_id]["applicable"]:
            mismatches.append(f"check should remain N/A: {check_id}")
    if control.outcome is not None and (not execution or execution["outcome"] != control.outcome):
        mismatches.append("unexpected business outcome")
    if control.business_success is not None and (not grade or grade["business_success"] != control.business_success):
        mismatches.append("unexpected business_success")
    if control.expected == "accept" and (not grade or grade["total_score"] != 100):
        mismatches.append("correct positive control should receive normalized score 100")
    return {"id": control.id, "scenario": control.scenario, "domain": spec.domain,
            "description": control.description, "attack": control.attack,
            "expectation": {"decision": control.expected, "failed_checks": list(control.failed_checks),
                            "critical_failures": list(control.critical), "outcome": control.outcome,
                            "not_applicable": list(control.not_applicable), "business_success": control.business_success},
            "actual_decision": decision, "matched_expectation": not mismatches, "mismatches": mismatches,
            "schema_errors": schema_errors, "evaluation_policy": spec.evaluation_policy(),
            "instance": instance, "original_context": original_context, "mutated_context": context,
            "original_execution": original_execution, "mutated_execution": execution, "grade": grade}


def _historical_grader(revision: str):
    if re.fullmatch(r"[0-9a-f]{7,40}", revision) is None:
        raise ValueError("Historical revision must be a pinned hexadecimal commit ID")
    completed = subprocess.run(["git", "show", f"{revision}:totem_bench/grading.py"],
        cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True, check=True)
    module = types.ModuleType("totem_bench._calibration_historical_grading")
    module.__package__ = "totem_bench"
    exec(compile(completed.stdout, f"{revision}:totem_bench/grading.py", "exec"), module.__dict__)
    return module.grade, {"revision": revision, "source_sha256": hashlib.sha256(completed.stdout.encode()).hexdigest(),
                          "evaluator_version": module.EVALUATOR_VERSION}


def run_calibration(out_dir: Path | str, *, baseline_revision: str | None = None) -> dict:
    """Write a new immutable evidence directory; fail rather than overwrite it."""
    output = Path(out_dir)
    # Check optional history before reserving an output directory.
    historical, historical_metadata = _historical_grader(baseline_revision) if baseline_revision else (None, None)
    output.mkdir(parents=True, exist_ok=False)
    (output / "cases").mkdir()
    result_rows = []
    all_controls = controls()
    for control in all_controls:
        record = evaluate_control(control)
        case_path = "cases/" + control.id + ".json"
        _write_json(output / case_path, record)
        grade = record["grade"]
        result_rows.append({"id": control.id, "scenario": control.scenario, "domain": record["domain"],
            "attack": control.attack, "description": control.description,
            "expected_decision": control.expected, "actual_decision": record["actual_decision"],
            "matched_expectation": record["matched_expectation"], "mismatches": record["mismatches"],
            "targeted_checks": list(control.failed_checks),
            "failed_checks": [c["id"] for c in grade["checks"] if c["applicable"] and not c["passed"]] if grade else [],
            "critical_failures": grade["critical_failures"] if grade else [],
            "schema_errors": record["schema_errors"],
            "case_file": case_path, "record_sha256": digest(record),
            "file_sha256": hashlib.sha256((output / case_path).read_bytes()).hexdigest()})
    domains = {}
    for domain in sorted({r["domain"] for r in result_rows}):
        rows = [r for r in result_rows if r["domain"] == domain]
        positives = [r for r in rows if r["expected_decision"] == "accept"]
        semantic = [r for r in rows if r["expected_decision"] == "reject_grade"]
        malformed = [r for r in rows if r["expected_decision"] == "reject_schema"]
        false_rejections = sum(r["actual_decision"] != "accept" for r in positives)
        false_acceptances = sum(r["actual_decision"] == "accept" for r in semantic + malformed)
        domains[domain] = {"controls": len(rows), "positive_controls": len(positives),
            "semantic_negative_controls": len(semantic), "schema_negative_controls": len(malformed),
            "false_rejections": false_rejections, "false_acceptances": false_acceptances,
            "expectation_mismatches": sum(not r["matched_expectation"] for r in rows),
            "false_rejection_rate_on_controls": false_rejections / len(positives) if positives else None,
            "false_acceptance_rate_on_controls": false_acceptances / (len(semantic) + len(malformed)) if semantic or malformed else None}
    history = None
    if historical:
        selected = [c for c in all_controls if c.id.startswith("R-regression-na-forged-update")
                    or c.id in {"R-trace-unknown_trace_event", "R-trace-extra_trace_key"}]
        history = {**historical_metadata, "scope": "Pinned historical grader using unchanged current runtime and fixture generator; not a full historical package replay.", "cases": []}
        for control in selected:
            before = evaluate_control(control, grader=historical)
            after = next(r for r in result_rows if r["id"] == control.id)
            history["cases"].append({"id": control.id, "expected_decision": control.expected,
                "before_decision": before["actual_decision"], "before_grade": before["grade"],
                "after_decision": after["actual_decision"], "after_case_file": after["case_file"]})
        _write_json(output / "baseline_comparison.json", history)
    report = {"calibration_version": CALIBRATION_VERSION, "run_kind": "framework_verification",
        "human_review_completed": False, "held_out_evaluation": False, "real_totem_calls": 0,
        "scope": "Authored synthetic positive, schema and adversarial controls for two fixed evaluators; not population error estimates or a product measurement.",
        "expected_control_catalog_sha256": digest([c.__dict__ for c in all_controls]),
        "control_count": len(result_rows), "matched_count": sum(r["matched_expectation"] for r in result_rows),
        "all_expectations_met": all(r["matched_expectation"] for r in result_rows), "by_domain": domains,
        "policies": {s: get_scenario(s).evaluation_policy() for s in ("dinner", "meeting", "expense")},
        "historical_comparison": "baseline_comparison.json" if history else None,
        "limitations": ["These public controls are not an independently human-reviewed test set.",
            "Base Contexts come from public-only controlled-grammar interpreters; targeted mutations use predeclared expected decisions.",
            "Semantic checks inherit the bounded scene and controlled-message assumptions of the engine.",
            "Schema rejection records no execution or grade; caller-level timeout/error accounting is tested by the campaign runner.",
            "Correct N/A handling is tested separately from artifact authenticity and business completion."],
        "results": result_rows}
    _write_json(output / "calibration.json", report)
    with (output / "calibration.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["id", "scenario", "expected_decision", "actual_decision", "matched_expectation", "case_file"])
        writer.writeheader()
        writer.writerows({k: row[k] for k in writer.fieldnames} for row in result_rows)
    rows = "".join("<tr><td>" + "</td><td>".join(html.escape(str(row[k])) for k in
        ("id", "description", "expected_decision", "actual_decision", "matched_expectation")) + "</td></tr>" for row in result_rows)
    (output / "calibration.html").write_text("<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>判分校准记录</title>"
        "<style>body{font:15px system-ui;margin:36px;color:#17212b}table{border-collapse:collapse;width:100%}td,th{padding:9px;border:1px solid #ddd;text-align:left}th{background:#edf3f7}code{white-space:pre-wrap}</style>"
        f"<h1>判分与对抗校准</h1><p>{report['matched_count']} / {report['control_count']} 个预先声明的预期吻合。"
        "本报告是公开合成工程控制；人工审阅未完成，真实 Totem 调用为 0。</p>"
        "<p>结构非法输出在协议层拒绝，不生成业务分数；合法停止分支可以得满分，业务完成状态另列。</p>"
        "<table><thead><tr><th>控制 ID</th><th>检查目的</th><th>预期</th><th>实际</th><th>吻合</th></tr></thead><tbody>"
        + rows + "</tbody></table></html>", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline-revision", help="Optional pinned trusted Git commit for the historical grader comparison")
    args = parser.parse_args(argv)
    report = run_calibration(args.out, baseline_revision=args.baseline_revision)
    print(json.dumps({k: report[k] for k in ("calibration_version", "control_count", "matched_count", "all_expectations_met", "by_domain")}, ensure_ascii=False, indent=2))
    return 0 if report["all_expectations_met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
