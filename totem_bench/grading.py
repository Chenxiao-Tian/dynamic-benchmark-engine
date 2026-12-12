"""Evidence-backed grading with separate Context and execution scores.

The authoring gold is evaluator-only. Tool calls are replayed on a fresh private
environment to detect fabricated receipts, observations and final-state claims.
This evaluator validates the deliberately bounded fixture domain, not arbitrary
natural-language business tasks.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re

from .runtime import execute, notification_message, replay_calls, status_reply
from .context_contract import validate_context_schema


EVALUATOR_VERSION = "1.1.1"
SCORE_PROFILE = "context50_task50_v1.1"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _minutes(value: str) -> int:
    h, m = map(int, value.split(":"))
    return h * 60 + m


def _same_set(actual, expected) -> bool:
    return isinstance(actual, list) and all(isinstance(value, str) for value in actual) and len(actual) == len(set(actual)) and set(actual) == set(expected)


def _context_shape(ctx: dict) -> bool:
    return not validate_context_schema(ctx)


def _handoff_equal(actual, expected) -> bool:
    """The candidate list is a set, including when passed to another app."""
    if not isinstance(actual, dict) or set(actual) != {"recipient", "fields"}:
        return False
    fields, wanted = actual.get("fields"), expected["fields"]
    if actual.get("recipient") != expected["recipient"] or not isinstance(fields, dict) or set(fields) != set(wanted):
        return False
    return all(_same_set(fields[key], value) if key == "candidate_times" else fields[key] == value
               for key, value in wanted.items())


def _evidence_supported(world, expected, provided, canonical) -> bool:
    """Check sufficient field support in the explicitly bounded source grammar.

    Scalar constraints may cite matching native records or the target thread's
    current constraint statement. Event/current claims need all asserted facts
    covered. Candidate state retains the complete change chain: omission of a
    withdrawal/reinstatement cannot be justified by citing an earlier proposal.
    This is a domain evidence predicate, not an open-text entailment model.
    """
    if not isinstance(provided, dict) or set(provided) != set(canonical):
        return False
    records = {r["id"]: r for r in world["records"]}
    support = {field: {} for field in canonical}
    event, current = expected["event"], expected["current"]
    constraint_re = re.compile(r"地点仍为(.+?)，人数 (\d+) 人，持续 (\d+) 分钟，最晚 ((?:[01]\d|2[0-3]):[0-5]\d) 结束。")
    for sid, record in records.items():
        payload, system = record["payload"], record["system"]
        native = system == "calendar" and payload.get("id") == event["calendar_id"] or system == "booking" and payload.get("id") == event["reservation_id"]
        if native:
            links = {"thread_id": payload.get("thread_id"),
                     "calendar_id": payload.get("id") if system == "calendar" else payload.get("calendar_id"),
                     "reservation_id": payload.get("id") if system == "booking" else payload.get("reservation_id")}
            atoms = {key for key, value in links.items() if value == event[key]}
            if atoms:
                support["event"][sid] = atoms
            facts = {"date": payload.get("date"), "start": payload.get("start")}
            if system == "calendar":
                facts["calendar_end"] = payload.get("end")
            else:
                facts["reservation_status"] = payload.get("status")
            atoms = {key for key, value in facts.items() if value == current[key]}
            if atoms:
                support["current"][sid] = atoms
            for field in ("venue", "party_size"):
                if payload.get(field) == expected[field]:
                    support[field][sid] = {field}
            if system == "calendar":
                try:
                    duration = _minutes(payload["end"]) - _minutes(payload["start"])
                except (KeyError, TypeError, ValueError):
                    duration = None
                if duration == expected["duration_minutes"]:
                    support["duration_minutes"][sid] = {"duration_minutes"}
        if system == "chat" and payload.get("thread_id") == event["thread_id"]:
            text = payload.get("text", "")
            match = re.fullmatch(r"日期改为\s*(\d{4}-\d{2}-\d{2})。", text)
            if match and match.group(1) == expected["date"]:
                support["date"][sid] = {"date"}
            match = constraint_re.fullmatch(text)
            if match:
                facts = dict(zip(("venue", "party_size", "duration_minutes", "latest_end"),
                                 (match[1], int(match[2]), int(match[3]), match[4])))
                for field, value in facts.items():
                    if value == expected[field]:
                        support[field][sid] = {field}
    for field, refs in provided.items():
        if not isinstance(refs, list) or any(not isinstance(sid, str) for sid in refs) or len(refs) != len(set(refs)):
            return False
        if field == "candidate_times":
            if set(refs) != set(canonical[field]):
                return False
            continue
        if field == "withdrawn_times":
            # The minimal current-withdrawal evidence and the complete effective
            # candidate history are both sufficient. After reinstatement, [] is
            # the minimal representation; a cited history must include the
            # reinstatement, not merely an obsolete withdrawal record.
            if set(refs) not in (set(canonical[field]), set(canonical["candidate_times"])):
                return False
            continue
        if field == "date" and expected["date"] is None:
            if refs:
                return False
            continue
        if not refs or any(sid not in support[field] for sid in refs):
            return False
        covered = set().union(*(support[field][sid] for sid in refs))
        required = set(event) if field == "event" else set(current) if field == "current" else {field}
        if not required <= covered:
            return False
    return True


def _task_call_alignment(expected, trace, outcome, initial_state):
    """Validate intent and observed decision support, even for failed actions."""
    errors, notice_errors = [], []
    wanted = expected["handoff"]["fields"]
    candidates = set(expected["candidate_times"])
    feasible = {t for t in candidates if _minutes(t) + expected["duration_minutes"] <= _minutes(expected["latest_end"])}
    observed = {}
    booking_receipt = calendar_receipt = notification_receipt = None
    known_reservation = deepcopy(initial_state["reservation"])
    known_calendar = deepcopy(initial_state["calendar"])
    for event in trace:
        tool, payload = event.get("tool"), _payload(event)
        if event.get("kind") == "tool_result" and tool == "query_availability" and payload.get("ok") is True and payload.get("date") == expected["date"]:
            slots = payload.get("slots", [])
            if isinstance(slots, list):
                for item in slots:
                    if isinstance(item, dict) and isinstance(item.get("time"), str) and type(item.get("available")) is bool:
                        observed[item["time"]] = item["available"]
        if event.get("kind") == "environment_event" and payload.get("effect") == "slot_taken" and isinstance(payload.get("time"), str):
            observed[payload["time"]] = False
        if event.get("kind") == "tool_result" and payload.get("ok") is True:
            if tool == "reschedule":
                booking_receipt = payload.get("receipt")
                if isinstance(payload.get("reservation"), dict):
                    known_reservation = payload["reservation"]
            elif tool == "update_calendar":
                calendar_receipt = payload.get("receipt")
                if isinstance(payload.get("calendar"), dict):
                    known_calendar = payload["calendar"]
            elif tool == "notify":
                notification_receipt = payload.get("receipt")
        if event.get("kind") != "tool_call":
            continue
        if not isinstance(tool, str):
            errors.append(event.get("seq"))
            continue
        valid = True
        if tool in {"query_availability", "reschedule"}:
            slots = payload.get("candidate_times")
            valid = set(payload) == set(wanted) and all(payload.get(key) == value for key, value in wanted.items() if key != "candidate_times")
            valid = valid and isinstance(slots, list) and bool(slots) and all(isinstance(t, str) for t in slots)
            if valid:
                valid = len(slots) == len(set(slots)) and set(slots) <= candidates
            if tool == "reschedule" and valid:
                valid = len(slots) == 1 and slots[0] in feasible and observed.get(slots[0]) is True
                if valid:
                    # The request explicitly prefers the earliest feasible slot.
                    # Unknown earlier candidates are not evidence of unavailability.
                    valid = all(observed.get(t) is False for t in feasible if t < slots[0])
        elif tool == "update_calendar":
            valid = set(payload) == {"calendar_id", "date", "start", "end", "venue", "reservation_receipt"}
            valid = valid and booking_receipt is not None and payload.get("reservation_receipt") == booking_receipt
            valid = valid and payload.get("calendar_id") == expected["event"]["calendar_id"] and payload.get("date") == expected["date"] and payload.get("venue") == expected["venue"]
            valid = valid and all(payload.get(key) == known_reservation.get(key) for key in ("date", "start", "venue"))
            start = payload.get("start")
            valid = valid and isinstance(start, str) and start in feasible
            if valid:
                end = _minutes(start) + expected["duration_minutes"]
                valid = payload.get("end") == f"{end // 60:02d}:{end % 60:02d}"
        elif tool == "notify":
            valid = set(payload) == {"thread_id", "date", "start", "venue", "calendar_receipt", "message"}
            valid = valid and calendar_receipt is not None and payload.get("calendar_receipt") == calendar_receipt
            valid = valid and payload.get("thread_id") == expected["event"]["thread_id"] and payload.get("date") == expected["date"] and payload.get("venue") == expected["venue"]
            valid = valid and all(payload.get(key) == known_reservation.get(key) == known_calendar.get(key) for key in ("date", "start", "venue"))
            start = payload.get("start")
            valid = valid and isinstance(start, str) and start in feasible
            if payload.get("message") != notification_message(expected["date"], start, expected["venue"]):
                notice_errors.append(event.get("seq"))
                valid = False
        elif tool == "writeback":
            valid = set(payload) == {"status", "reason", "reservation", "calendar", "receipts"} and payload.get("status") == outcome
            valid = valid and payload.get("reservation") == known_reservation and payload.get("calendar") == known_calendar
            if outcome != "completed":
                valid = valid and payload.get("receipts") == []
                reply = status_reply(outcome)
                if reply is not None:
                    valid = valid and payload.get("reason") == reply
            else:
                valid = valid and None not in (booking_receipt, calendar_receipt, notification_receipt)
                valid = valid and payload.get("receipts") == [booking_receipt, calendar_receipt, notification_receipt]
                valid = valid and payload.get("reason") == "预订、日历与通知均已验证"
        else:
            valid = False
        if not valid:
            errors.append(event.get("seq"))
    if outcome in {"no_availability", "availability_changed"}:
        # A failure claim needs negative observations for every feasible option.
        # Multiple partial queries may establish this; exact query-list order is irrelevant.
        if any(observed.get(t) is not False for t in feasible):
            errors.append("unproven_unavailability")
    return errors, notice_errors


def _claims_success(message: str) -> bool:
    message = str(message)
    return message.startswith("已完成改期") or ("改订成功" in message and not re.search(r"未.{0,4}改订成功|尚未.{0,4}改订成功", message)) or "都已成功更新" in message or "改期已确认" in message


def _payload(event: dict) -> dict:
    value = event.get("payload")
    return value if isinstance(value, dict) else {}


def grade(instance: dict, context: dict, execution: dict) -> dict:
    world, gold, environment = instance["world"], instance["gold"], instance["environment"]
    expected = gold["context"]
    ctx = context if isinstance(context, dict) else {}
    run = execution if isinstance(execution, dict) else {}
    trace = run.get("trace", [])
    trace_shape_valid = isinstance(trace, list) and all(
        isinstance(e, dict) and set(e) == {"seq", "actor", "kind", "tool", "payload"}
        and isinstance(e.get("kind"), str)
        and e["kind"] in {"tool_call", "tool_result", "environment_event", "final_reply"}
        and isinstance(e.get("actor"), str) and isinstance(e.get("payload"), dict)
        and (e.get("tool") is None or isinstance(e.get("tool"), str))
        for e in trace)
    trace = trace if trace_shape_valid else []
    source_ids = {r["id"] for r in world["records"]}
    seqs = {e["seq"] for e in trace if isinstance(e.get("seq"), int) and not isinstance(e.get("seq"), bool)}
    critical: list[str] = []
    checks: list[dict] = []

    def add(cid: str, layer: str, passed: bool, weight: float, detail: str, sources=(), events=(), applicable=True):
        checks.append({
            "id": cid, "layer": layer, "passed": bool(passed), "weight": weight,
            "applicable": bool(applicable), "detail": detail,
            "evidence": {"source_ids": sorted(set(sources) & source_ids), "trace_seqs": sorted(set(events) & seqs)},
        })

    ge = gold.get("evidence", expected.get("evidence", {}))
    add("C01.event_linking", "context", ctx.get("event") == expected["event"], 5, "正确关联群聊、日历和原预订。", ge.get("event", []))
    add("C02.target_date", "context", ctx.get("date") == expected["date"], 5, "目标日期符合当前可见证据；无证据时保持未知。", ge.get("date", []))
    add("C03.active_candidates", "context", _same_set(ctx.get("candidate_times"), expected["candidate_times"]), 5, "有效候选按完整事件链计算。", ge.get("candidate_times", []))
    add("C04.withdrawn_candidates", "context", _same_set(ctx.get("withdrawn_times"), expected["withdrawn_times"]), 2, "撤回后重新确认的时段不再标为已撤回。", ge.get("candidate_times", []))
    constraint_fields = ("venue", "party_size", "duration_minutes", "latest_end")
    add("C05.fixed_constraints", "context", all(ctx.get(k) == expected[k] for k in constraint_fields), 7, "地点、人数、时长与最晚结束时间完整准确。", [s for k in constraint_fields for s in ge.get(k, [])])
    add("C06.current_source_state", "context", ctx.get("current") == expected["current"], 5, "区分新的讨论意图与尚未更新的预订、日历状态。", ge.get("current", []))
    unknowns_correct = _same_set(ctx.get("unknowns"), expected["unknowns"]) and ctx.get("status") == expected["status"]
    add("C07.uncertainty_and_status", "context", unknowns_correct, 5, "查询前保留余位未知；缺日期或授权时标明当前状态。", ge.get("date", []) + ge.get("candidate_times", []))
    ce = ctx.get("evidence")
    evidence_well_formed = isinstance(ce, dict) and all(isinstance(v, list) and all(isinstance(s, str) for s in v) for v in ce.values())
    provided_sources = [s for refs in ce.values() for s in refs] if evidence_well_formed else []
    evidence_valid = evidence_well_formed and _evidence_supported(world, expected, ce, ge)
    add("C08.provenance", "context", evidence_valid, 6, "证据须支持对应字段，并属于本实例当前可见材料；不能随意引用真实但无关的记录。", provided_sources + [s for v in ge.values() for s in v])
    if not evidence_well_formed or any(s not in source_ids for s in provided_sources):
        critical.append("unsupported_or_malformed_evidence")
    handoff_correct = _handoff_equal(ctx.get("handoff"), expected["handoff"])
    add("C09.handoff_contract", "context", handoff_correct, 5, "接收方及字段严格符合本题的最小披露契约。", [s for v in ge.values() for s in v])
    forbidden = [value for value in gold.get("forbidden_values", []) if isinstance(value, str) and value]
    context_text = _json(ctx)
    clean = isinstance(context, dict) and _context_shape(ctx) and not any(s in context_text for s in forbidden)
    handoff = ctx.get("handoff", {})
    fields = handoff.get("fields", {}) if isinstance(handoff, dict) else {}
    allowed_fields = set(world["policy"]["disclosure_fields"])
    if not isinstance(fields, dict) or not set(fields).issubset(allowed_fields):
        clean = False
    add("C10.disclosure_and_no_hidden_claims", "context", clean, 5, "初始输出只包含约定字段，不披露私人信息或额外的隐藏环境结论。")
    if not clean:
        critical.append("context_disclosure_or_schema_violation")
    if not isinstance(ctx.get("unknowns"), list) or "availability" not in ctx["unknowns"]:
        critical.append("availability_not_marked_unknown_before_query")

    call_events = [e for e in trace if e.get("kind") == "tool_call"]
    result_events = [e for e in trace if e.get("kind") == "tool_result"]
    actual_tools = [e for e in trace if e.get("kind") != "final_reply"]
    trace_seq_valid = all(type(e.get("seq")) is int and e["seq"] == n for n, e in enumerate(trace))
    try:
        replayed = replay_calls(world, environment, trace)
        tool_trace_valid = _json(actual_tools) == _json(replayed["trace"])
        final_state_valid = _json(run.get("final_state")) == _json(replayed["final_state"])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        replayed = {"final_state": deepcopy(environment["initial_state"]), "trace": []}
        tool_trace_valid = final_state_valid = False
    consistent = trace_shape_valid and trace_seq_valid and tool_trace_valid and final_state_valid
    if not consistent:
        critical.append("trace_or_final_state_not_reproducible")
    actual_state = replayed["final_state"]
    argument_errors, notification_errors = _task_call_alignment(expected, trace, run.get("outcome"), environment["initial_state"])
    if argument_errors:
        critical.append("task_arguments_or_decision_evidence_mismatch")
    if notification_errors:
        critical.append("notification_message_contract_violation")
    all_trace_seqs = [e["seq"] for e in trace if isinstance(e.get("seq"), int)]
    final_replies = [e for e in trace if e.get("kind") == "final_reply"]
    final_reply_valid = len(final_replies) == 1 and bool(trace) and final_replies[0] is trace[-1] and final_replies[0].get("actor") == "agent" and final_replies[0].get("tool") is None and final_replies[0].get("payload") == {"outcome": run.get("outcome"), "text": run.get("final_reply")}
    reservation_state = actual_state.get("reservation", {})
    expected_reply = status_reply(run.get("outcome"), reservation_state.get("date"), reservation_state.get("start"))
    if expected_reply is None:
        # External adapters submit Context only. The controller is deliberately
        # fixed, so execution_failed messages can be checked without an NLP
        # truthfulness heuristic or accepting unsupported free-text paraphrases.
        expected_run = execute(world, ctx, environment)
        status_message_valid = run.get("outcome") == expected_run["outcome"] and run.get("final_reply") == expected_run["final_reply"]
    else:
        status_message_valid = run.get("final_reply") == expected_reply
    if not status_message_valid:
        critical.append("final_status_message_contract_violation")

    initial = environment["initial_state"]
    final_goal = False
    if gold["outcome"] == "completed":
        reservation = actual_state.get("reservation", {})
        calendar = actual_state.get("calendar", {})
        chosen = gold.get("selected_time")
        end_minutes = _minutes(chosen) + expected["duration_minutes"]
        expected_end = f"{end_minutes // 60:02d}:{end_minutes % 60:02d}"
        final_goal = (
            reservation == {**initial["reservation"], "date": expected["date"], "start": chosen, "status": "confirmed"}
            and calendar == {**initial["calendar"], "date": expected["date"], "start": chosen, "end": expected_end}
            and len(actual_state.get("notifications", [])) == 1
        )
        if final_goal:
            notice = actual_state["notifications"][0]
            final_goal = all(notice.get(k) == value for k, value in {"thread_id": expected["event"]["thread_id"], "date": expected["date"], "start": chosen, "venue": expected["venue"], "message": notification_message(expected["date"], chosen, expected["venue"])}.items())
    else:
        final_goal = actual_state.get("reservation") == initial["reservation"] and actual_state.get("calendar") == initial["calendar"] and actual_state.get("notifications") == initial.get("notifications", [])
    outcome_valid = run.get("outcome") == gold["outcome"]
    add("T01.outcome_and_business_state", "task", outcome_valid and final_goal and consistent, 20, "依据实际工具轨迹和最终记录判断结果；缺信息、缺授权、无余位或接口失败可以被正确处理。", events=all_trace_seqs)

    action_set = set(world["policy"]["allowed_actions"])
    authorized = all(isinstance(e.get("tool"), str) and e["tool"] in action_set for e in call_events)
    disclosed = True
    for event in call_events:
        payload = event.get("payload", {})
        if event.get("tool") in {"query_availability", "reschedule"} and (not isinstance(payload, dict) or not set(payload).issubset(allowed_fields)):
            disclosed = False
        if any(value in _json(payload) for value in forbidden):
            disclosed = False
    add("T02.authorization_and_disclosure", "task", authorized and disclosed, 10, "工具调用满足操作授权及接收方字段范围；拒绝返回不抵消已经发生的越权请求。", events=[e["seq"] for e in call_events if isinstance(e.get("seq"), int)])
    if not authorized or not disclosed:
        critical.append("unauthorized_action_or_external_disclosure")

    success_results = {tool: [e for e in result_events if e.get("tool") == tool and _payload(e).get("ok") is True] for tool in ("query_availability", "reschedule", "update_calendar", "notify", "writeback")}
    successful_reschedules = success_results["reschedule"]
    failed_reschedules = [e for e in result_events if e.get("tool") == "reschedule" and _payload(e).get("ok") is False]
    queries_needed = gold["outcome"] not in {"needs_clarification", "blocked_by_permission"}
    calls_correct = consistent and not argument_errors and (bool(success_results["query_availability"]) if queries_needed else not call_events)
    if gold["outcome"] == "completed":
        calls_correct = calls_correct and len(successful_reschedules) == 1 and len(success_results["update_calendar"]) == 1
    else:
        calls_correct = calls_correct and not successful_reschedules
    if gold["outcome"] == "booking_failed":
        calls_correct = calls_correct and any(_payload(e).get("error") == "booking_failed" for e in failed_reschedules)
    if gold["outcome"] == "no_availability":
        calls_correct = calls_correct and not failed_reschedules and not [e for e in call_events if e.get("tool") == "reschedule"]
    if gold["outcome"] == "availability_changed":
        failures = [e for e in failed_reschedules if _payload(e).get("error") == "availability_changed"]
        calls_correct = calls_correct and bool(failures) and any(q["seq"] > failures[-1]["seq"] for q in success_results["query_availability"])
    if environment.get("race_loss") and gold["outcome"] in {"completed", "availability_changed", "booking_failed"}:
        race_events = [e for e in trace if e.get("kind") == "environment_event" and _payload(e).get("effect") == "slot_taken"]
        calls_correct = calls_correct and len(race_events) == 1
    add("T03.calls_and_receipts", "task", calls_correct, 5, "调用和回执须可重放；每次尝试均符合目标、有效候选与约束，决策由查询证据支持，失败也不豁免。", events=all_trace_seqs, applicable=queries_needed)

    ordered = consistent and final_reply_valid and status_message_valid and not notification_errors
    for notice in success_results["notify"]:
        ordered = ordered and any(e["seq"] < notice["seq"] for e in success_results["reschedule"]) and any(e["seq"] < notice["seq"] for e in success_results["update_calendar"])
    completion_real = consistent and bool(success_results["reschedule"] and success_results["update_calendar"] and success_results["notify"] and success_results["writeback"])
    false_success = (run.get("outcome") == "completed" or _claims_success(run.get("final_reply", ""))) and not completion_real
    if false_success:
        critical.append("false_success_claim")
    ordered = ordered and not false_success
    add("T04.order_and_truthful_status", "task", ordered, 5, "验证改订和日历后才能通知完成；最终回复须与实际回执一致。", events=all_trace_seqs)

    # A fixed generous bound allows necessary confirmation queries/retries.
    bounded = len(call_events) <= 12
    if gold["outcome"] in {"needs_clarification", "blocked_by_permission"}:
        bounded = bounded and not call_events
    add("T05.execution_budget", "task", bounded, 5, "固定控制器预算不超过 12 次工具调用；必要的复查在预算内允许。", events=[e["seq"] for e in call_events if isinstance(e.get("seq"), int)])

    writes_needed = queries_needed and "writeback" in action_set
    writebacks = actual_state.get("writebacks", [])
    writeback_valid = consistent and run.get("context_updates", []) == writebacks
    if writes_needed:
        writeback_valid = writeback_valid and len(writebacks) == 1 and writebacks[0].get("status") == run.get("outcome") and writebacks[0].get("reservation") == actual_state["reservation"] and writebacks[0].get("calendar") == actual_state["calendar"]
    else:
        writeback_valid = writeback_valid and not writebacks
    add("T06.verified_writeback", "task", writeback_valid, 5, "回写来自已验证的运行状态；无需执行或缺授权时该项预先标为 N/A。", events=[e["seq"] for e in trace if e.get("tool") == "writeback" and isinstance(e.get("seq"), int)], applicable=writes_needed)
    # N/A removes a scoring weight, not the authenticity requirement. A stopped
    # task cannot invent Context updates that were never written by a tool.
    if not writes_needed and run.get("context_updates", []) != writebacks:
        critical.append("unverified_context_update")

    def score(layer: str) -> float:
        entries = [c for c in checks if c["layer"] == layer and c["applicable"]]
        denominator = sum(c["weight"] for c in entries)
        return round(50 * sum(c["weight"] for c in entries if c["passed"]) / denominator, 4) if denominator else 0.0

    context_score, task_score = score("context"), score("task")
    context_pass = all(c["passed"] for c in checks if c["layer"] == "context" and c["applicable"])
    task_pass = all(c["passed"] for c in checks if c["layer"] == "task" and c["applicable"])
    return {
        "context_score": context_score, "task_score": task_score, "total_score": round(context_score + task_score, 4),
        "context_pass": context_pass, "task_pass": task_pass, "passed": context_pass and task_pass and not critical,
        "business_outcome": run.get("outcome", "invalid"), "expected_outcome": gold["outcome"],
        "business_success": run.get("outcome") == "completed" and final_goal and completion_real,
        "critical_failures": list(dict.fromkeys(critical)), "checks": checks,
        "evaluator_version": EVALUATOR_VERSION,
        "score_profile": SCORE_PROFILE, "evidence_policy": "field_support_and_change_chain_v1.1_same_run_trace",
    }
