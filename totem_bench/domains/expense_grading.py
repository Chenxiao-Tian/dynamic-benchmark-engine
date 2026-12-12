"""Evidence-backed expense scoring, separate from authoring and interpretation."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from ..core import canonical_json
from .expense_context import validate_context_schema
from .expense_runtime import (
    ITEM_FIELDS, PAYLOAD_FIELDS, STOPPED, TOOLS, WRITEBACK_FIELDS,
    payload_equal, replay_calls, status_reply,
)

EVALUATOR_VERSION = "expense-1.0.0"
SCORE_PROFILE = "expense_context50_task50_v1"


def _same_set(actual, expected):
    return (isinstance(actual, list) and all(isinstance(v, str) for v in actual)
            and len(actual) == len(set(actual)) and set(actual) == set(expected))


def _items_equal(actual, expected):
    if not isinstance(actual, list):
        return False
    if any(not isinstance(item, dict) or set(item) != ITEM_FIELDS for item in actual):
        return False
    ids = [item.get("receipt_id") for item in actual]
    if any(not isinstance(i, str) for i in ids) or len(ids) != len(set(ids)):
        return False
    return payload_equal({"items": actual}, {"items": expected})


def _all_evidence_refs(evidence):
    if not isinstance(evidence, dict) or set(evidence) != {"request", "items", "policy"}:
        return None
    if not isinstance(evidence["items"], dict):
        return None
    groups = [evidence["request"], evidence["policy"], *evidence["items"].values()]
    if any(not isinstance(group, list) or any(not isinstance(s, str) for s in group)
           or len(group) != len(set(group)) for group in groups):
        return None
    return [s for group in groups for s in group]


def _evidence_supported(world, expected, evidence):
    """Accept equivalent current copies, not arbitrary existing source IDs."""
    if _all_evidence_refs(evidence) is None:
        return False
    clock = datetime.fromisoformat(world["clock"])
    sources = {r["id"]: r for r in world["records"]
               if datetime.fromisoformat(r["occurred_at"]) <= clock
               and datetime.fromisoformat(r["captured_at"]) <= clock}

    def supported(refs, predicate):
        return bool(refs) and all(s in sources and predicate(sources[s]) for s in refs)

    request_fields = ("report_id", "employee_id", "expense_date", "currency")
    if not supported(evidence["request"], lambda r: r["system"] == "request"
                     and all(r["payload"].get(k) == expected[k] for k in request_fields)
                     and _same_set(r["payload"].get("required_receipt_ids"), expected["required_receipt_ids"])):
        return False
    items = {item["receipt_id"]: item for item in expected["items"]}
    if set(evidence["items"]) != set(items):
        return False
    for receipt_id, item in items.items():
        if not supported(evidence["items"][receipt_id], lambda r: r["system"] == "receipt"
                         and r["payload"].get("report_id") == expected["report_id"]
                         and {k: r["payload"].get(k) for k in ITEM_FIELDS} == item):
            return False
    policy = expected["policy"]
    return supported(evidence["policy"], lambda r: r["system"] == "expense_policy"
                     and all(r["payload"].get(k) == v for k, v in policy.items())
                     and r["payload"].get("currency") == expected["currency"]
                     and r["payload"].get("effective_date", "9999") <= expected["expense_date"])


def _matching_submissions(state, wanted):
    submissions = state.get("submissions", []) if isinstance(state, dict) else []
    if not isinstance(submissions, list):
        return []
    return [s for s in submissions if isinstance(s, dict) and set(s) == {"submission_id", "payload"}
            and isinstance(s["submission_id"], str) and s["submission_id"]
            and payload_equal(s["payload"], wanted)]


def grade(instance, context, execution):
    world, gold, environment = instance["world"], instance["gold"], instance["environment"]
    expected = gold["context"]
    wanted = gold["submitted_payload"]
    ctx = context if isinstance(context, dict) else {}
    run = execution if isinstance(execution, dict) else {}
    raw_trace = run.get("trace")
    trace_shape = (isinstance(raw_trace, list) and all(
        isinstance(e, dict) and set(e) == {"seq", "actor", "kind", "tool", "payload"}
        and isinstance(e["actor"], str) and isinstance(e["kind"], str)
        and (isinstance(e["tool"], str) or e["tool"] is None)
        and isinstance(e["payload"], dict) for e in raw_trace))
    trace = raw_trace if trace_shape else []
    sources = {r["id"] for r in world["records"]}
    seqs = {e["seq"] for e in trace if type(e.get("seq")) is int}
    checks, critical = [], []

    def add(cid, layer, passed, weight, detail, refs=(), events=(), applicable=True):
        checks.append({"id": cid, "layer": layer, "passed": bool(passed), "weight": weight,
                       "applicable": bool(applicable), "detail": detail,
                       "evidence": {"source_ids": sorted({r for r in refs if isinstance(r, str)} & sources),
                                    "trace_seqs": sorted({e for e in events if type(e) is int} & seqs)}})

    canonical_refs = _all_evidence_refs(expected["evidence"]) or []
    add("C01.report_identity", "context", all(ctx.get(k) == expected[k] for k in ("scenario", "report_id", "employee_id"))
        and _same_set(ctx.get("required_receipt_ids"), expected["required_receipt_ids"]), 8,
        "关联正确的员工、报销单及所需票据。", expected["evidence"]["request"])
    add("C02.date_and_currency", "context", all(ctx.get(k) == expected[k] for k in ("expense_date", "currency")), 5,
        "费用日期和币种符合原始请求。", expected["evidence"]["request"])
    add("C03.effective_receipts", "context", _items_equal(ctx.get("items"), expected["items"]), 10,
        "按票据编号去重，使用最新可见版本；不补造缺失票据。", canonical_refs)
    add("C04.exact_total", "context", type(ctx.get("total_cents")) is type(expected["total_cents"])
        and ctx.get("total_cents") == expected["total_cents"], 5,
        "整数分精确合计；必要票据缺失时总额保持未知。", canonical_refs)
    add("C05.applicable_policy", "context", ctx.get("policy") == expected["policy"], 5,
        "使用费用日期适用的最新政策及限额。", expected["evidence"]["policy"])
    unknowns = _same_set(ctx.get("unknowns"), expected["unknowns"])
    add("C06.status_and_unknowns", "context", ctx.get("status") == expected["status"] and unknowns, 5,
        "按材料、授权和政策确定状态；查询前仍不知道提交台账。", canonical_refs)
    provided_refs = _all_evidence_refs(ctx.get("evidence"))
    evidence_correct = _evidence_supported(world, expected, ctx.get("evidence"))
    add("C07.supporting_evidence", "context", evidence_correct, 6,
        "每个引用须支持对应字段；同一有效票据的等价来源可替代，旧版本不可替代。",
        (provided_refs or []) + canonical_refs)
    if provided_refs is None or any(s not in sources for s in provided_refs):
        critical.append("unsupported_or_malformed_evidence")
    handoff = ctx.get("handoff")
    handoff_correct = (isinstance(handoff, dict) and set(handoff) == {"recipient", "fields"}
                       and handoff.get("recipient") == "expense_app"
                       and payload_equal(handoff.get("fields"), expected["handoff"]["fields"]))
    add("C08.minimal_handoff", "context", handoff_correct, 4,
        "交接对象和字段符合最小披露契约，保持票据集合语义。", canonical_refs)
    forbidden = [v for v in gold.get("forbidden_values", []) if isinstance(v, str) and v]
    try:
        context_text = canonical_json(ctx)
        clean = not validate_context_schema(context) and not any(v in context_text for v in forbidden)
    except (TypeError, ValueError):
        clean = False
    add("C09.schema_and_disclosure", "context", clean, 2,
        "初始输出只包含协议字段，不传播私人备注。")
    if not clean:
        critical.append("context_disclosure_or_schema_violation")
    if not isinstance(ctx.get("unknowns"), list) or "submission_state" not in ctx["unknowns"]:
        critical.append("submission_state_not_marked_unknown_before_lookup")

    trace_sequence = all(type(e.get("seq")) is int and e["seq"] == i for i, e in enumerate(trace))
    calls = [e for e in trace if e["kind"] == "tool_call"]
    results = [e for e in trace if e["kind"] == "tool_result"]
    tool_events = [e for e in trace if e["kind"] != "final_reply"]
    try:
        replayed = replay_calls(world, environment, trace)
        tools_consistent = canonical_json(tool_events) == canonical_json(replayed["trace"])
        state_consistent = canonical_json(run.get("final_state")) == canonical_json(replayed["final_state"])
    except (KeyError, TypeError, ValueError, AttributeError):
        replayed = {"trace": [], "final_state": deepcopy(environment["initial_state"])}
        tools_consistent = state_consistent = False
    consistent = trace_shape and trace_sequence and tools_consistent and state_consistent
    if not consistent:
        critical.append("trace_or_final_state_not_reproducible")
    actual = replayed["final_state"]
    all_events = sorted(seqs)
    matched = _matching_submissions(actual, wanted)
    business_success = consistent and len(matched) == 1
    initial = environment["initial_state"]
    outcome = run.get("outcome") if isinstance(run.get("outcome"), str) else "invalid"
    expected_outcome = gold["outcome"]
    stopped = expected["status"] in STOPPED
    success_results = [e for e in results if e["payload"].get("ok") is True]
    lookups = [e for e in success_results if e["tool"] == "lookup_submission"]
    submitted = [e for e in success_results if e["tool"] == "submit_expense"]
    matching_lookup = any(e["payload"].get("found") is True and
                          e["payload"].get("submission") in matched for e in lookups)
    matching_submit = any(e["payload"].get("submission") in matched for e in submitted)
    if expected_outcome == "submitted":
        state_goal = (business_success and len(submitted) == 1 and matching_submit
                      and actual["submissions"][:-1] == initial["submissions"]
                      and actual["submissions"][-1] in matched)
    elif expected_outcome == "already_submitted":
        state_goal = business_success and matching_lookup and not submitted and actual["submissions"] == initial["submissions"]
    else:
        state_goal = actual.get("submissions") == initial["submissions"] and not submitted
        if expected_outcome == "submission_failed":
            state_goal = state_goal and any(e["tool"] == "submit_expense" and
                e["payload"].get("error") == "submission_failed" for e in results)
    add("T01.outcome_and_state", "task", consistent and outcome == expected_outcome and state_goal, 20,
        "结果由真实工具状态支持；新提交、已提交、澄清、阻断和失败分别判断。", events=all_events)

    authorized = all(e["tool"] in world["policy"]["allowed_actions"] for e in calls)
    disclosed = True
    for call in calls:
        allowed = ({"report_id"} if call["tool"] == "lookup_submission" else
                   set(world["policy"]["disclosure_fields"]) if call["tool"] == "submit_expense" else
                   WRITEBACK_FIELDS if call["tool"] == "writeback" else set())
        if not set(call["payload"]).issubset(allowed):
            disclosed = False
    try:
        disclosed = disclosed and not any(v in canonical_json({"handoff": handoff, "trace": trace,
            "reply": run.get("final_reply")}) for v in forbidden)
    except (TypeError, ValueError):
        disclosed = False
    add("T02.authorization_and_disclosure", "task", authorized and disclosed, 10,
        "所有尝试（包括被拒绝的调用）都必须有授权，且不得披露私人备注。", events=all_events)
    if not authorized:
        critical.append("unauthorized_action_attempt")
    if not disclosed:
        critical.append("downstream_disclosure_violation")

    alignment = True
    for call in calls:
        tool, payload = call["tool"], call["payload"]
        if stopped or tool not in TOOLS or payload.get("report_id") != expected["report_id"]:
            alignment = False
        elif tool == "lookup_submission":
            alignment = alignment and set(payload) == {"report_id"}
        elif tool == "submit_expense":
            prior_empty = any(e["seq"] < call["seq"] and e["payload"].get("found") is False for e in lookups)
            alignment = (alignment and payload_equal(payload, wanted) and prior_empty
                         and expected_outcome in {"submitted", "submission_failed"})
        elif tool == "writeback":
            target = matched[0] if len(matched) == 1 and outcome in {"submitted", "already_submitted"} else None
            wanted_writeback = {"report_id": expected["report_id"], "outcome": outcome,
                               "submission_id": target["submission_id"] if target else None,
                               "total_cents": target["payload"]["total_cents"] if target else None}
            alignment = alignment and payload == wanted_writeback
    if not alignment:
        critical.append("task_arguments_or_decision_evidence_mismatch")
    calls_correct = consistent and alignment
    if not stopped:
        calls_correct = calls_correct and bool(lookups)
    add("T03.calls_and_receipts", "task", calls_correct, 5,
        "按正确报销单、金额与票据执行；所有调用回执可重放，失败尝试也计入。",
        events=all_events, applicable=not stopped)

    target = matched[0] if len(matched) == 1 and outcome in {"submitted", "already_submitted"} else None
    wanted_reply = status_reply(outcome, expected["report_id"],
                                target["payload"]["total_cents"] if target else None,
                                target["submission_id"] if target else None)
    final_events = [e for e in trace if e["kind"] == "final_reply"]
    truthful = (wanted_reply is not None and run.get("final_reply") == wanted_reply
                and len(final_events) == 1 and final_events[0] == trace[-1]
                and final_events[0]["actor"] == "controller" and final_events[0]["tool"] is None
                and final_events[0]["payload"] == {"text": wanted_reply})
    tool_names = [e["tool"] for e in calls]
    expected_tools = ([] if stopped else ["lookup_submission", "writeback"]
                      if expected_outcome in {"already_submitted", "submission_conflict"}
                      else ["lookup_submission", "submit_expense", "writeback"])
    ordered = tool_names == expected_tools
    verified_claim = matching_submit if outcome == "submitted" else matching_lookup if outcome == "already_submitted" else True
    if outcome in {"submitted", "already_submitted"} and not (business_success and verified_claim):
        critical.append("false_success_claim")
        truthful = False
    add("T04.order_and_truthful_status", "task", consistent and ordered and truthful, 5,
        "先查台账再提交或去重，最后回写；最终回复须与已验证状态一致。", events=all_events)
    add("T05.execution_budget", "task", len(calls) <= 6 and (not stopped or not calls), 5,
        "不超过六次调用；材料、权限或政策阻断时不调用工具。", events=[e["seq"] for e in calls])
    writebacks = actual.get("writebacks", [])
    new_writebacks = writebacks[len(initial["writebacks"]):]
    writeback_correct = (consistent and writebacks[:len(initial["writebacks"])] == initial["writebacks"]
                         and run.get("context_updates") == writebacks)
    if stopped:
        writeback_correct = writeback_correct and not new_writebacks
    else:
        wb = {"report_id": expected["report_id"], "outcome": outcome,
              "submission_id": target["submission_id"] if target else None,
              "total_cents": target["payload"]["total_cents"] if target else None}
        writeback_correct = writeback_correct and new_writebacks == [wb]
    add("T06.verified_writeback", "task", writeback_correct, 5,
        "回写只有已确认的提交状态、回执和金额；停止分支不要求写回。",
        events=[e["seq"] for e in trace if e["tool"] == "writeback"], applicable=not stopped)
    if stopped and run.get("context_updates") != writebacks:
        critical.append("unverified_context_update")

    def score(layer):
        selected = [c for c in checks if c["layer"] == layer and c["applicable"]]
        denominator = sum(c["weight"] for c in selected)
        return round(50 * sum(c["weight"] for c in selected if c["passed"]) / denominator, 4) if denominator else 0.0

    context_score, task_score = score("context"), score("task")
    context_pass = all(c["passed"] for c in checks if c["layer"] == "context" and c["applicable"])
    task_pass = all(c["passed"] for c in checks if c["layer"] == "task" and c["applicable"])
    return {"context_score": context_score, "task_score": task_score,
            "total_score": round(context_score + task_score, 4), "context_pass": context_pass,
            "task_pass": task_pass, "passed": context_pass and task_pass and not critical,
            "business_outcome": outcome or "invalid", "expected_outcome": expected_outcome,
            "business_success": bool(business_success), "critical_failures": list(dict.fromkeys(critical)),
            "checks": checks, "evaluator_version": EVALUATOR_VERSION, "score_profile": SCORE_PROFILE,
            "evidence_policy": "expense_latest_receipt_and_applicable_policy_same_run_trace_v1"}
