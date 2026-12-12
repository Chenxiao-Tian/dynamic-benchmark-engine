"""Deterministic expense tools and a fixed, source-only downstream controller.

This module never receives gold in its controller. It submits synthetic reports,
not payments. The tool proxy is a data-flow boundary, not a security sandbox.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime

from ..core import canonical_json, digest

RUNTIME_VERSION = "expense-1.0.0"
CONTROLLER_VERSION = "expense-fixed-v1"
TOOLS = {"lookup_submission", "submit_expense", "writeback"}
STOPPED = {"needs_clarification", "blocked_by_permission", "policy_violation"}
PAYLOAD_FIELDS = {"report_id", "employee_id", "expense_date", "currency", "items", "total_cents"}
ITEM_FIELDS = {"receipt_id", "revision", "amount_cents", "currency", "expense_date", "merchant"}
WRITEBACK_FIELDS = {"report_id", "outcome", "submission_id", "total_cents"}


def _canonical_payload(value):
    result = deepcopy(value)
    if isinstance(result, dict) and isinstance(result.get("items"), list):
        result["items"] = sorted(result["items"], key=canonical_json)
    return result


def payload_equal(left, right):
    """Receipt order is immaterial; multiplicity and all field values still matter."""
    try:
        return canonical_json(_canonical_payload(left)) == canonical_json(_canonical_payload(right))
    except (TypeError, ValueError):
        return False


def status_reply(outcome, report_id=None, total_cents=None, submission_id=None):
    """Exact controlled-message contract; this is not an open-language judge."""
    replies = {
        "needs_clarification": "所需票据材料不完整，请补充确认；尚未提交报销。",
        "blocked_by_permission": "当前缺少提交报销所需的操作授权，尚未执行写入。",
        "policy_violation": "报销总额超过当前适用政策上限，尚未提交；请核实材料或申请处理。",
        "submission_failed": "提交接口返回失败，尚未形成新的报销提交；已保留原记录。",
        "submission_conflict": "发现同一报销单已有不同内容的提交，未覆盖或重复提交；请人工核实。",
    }
    if outcome == "submitted":
        return f"已提交报销单 {report_id}：CNY {total_cents} 分，回执 {submission_id}；提交记录已验证。"
    if outcome == "already_submitted":
        return f"报销单 {report_id} 已有内容一致的提交：CNY {total_cents} 分，回执 {submission_id}；未重复提交。"
    return replies.get(outcome)


def _valid_payload(payload):
    if not isinstance(payload, dict) or set(payload) != PAYLOAD_FIELDS:
        return False
    if not all(isinstance(payload[k], str) and payload[k] for k in ("report_id", "employee_id", "expense_date")):
        return False
    if payload["currency"] != "CNY" or type(payload["total_cents"]) is not int or payload["total_cents"] <= 0:
        return False
    try:
        if date.fromisoformat(payload["expense_date"]).isoformat() != payload["expense_date"]:
            return False
    except (TypeError, ValueError):
        return False
    items = payload["items"]
    if not isinstance(items, list) or not items:
        return False
    ids = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != ITEM_FIELDS:
            return False
        if not all(isinstance(item[k], str) and item[k] for k in ("receipt_id", "merchant")):
            return False
        if item["receipt_id"] in ids:
            return False
        ids.add(item["receipt_id"])
        if any(type(item[k]) is not int or item[k] <= 0 for k in ("revision", "amount_cents")):
            return False
        if item["expense_date"] != payload["expense_date"] or item["currency"] != payload["currency"]:
            return False
    return payload["total_cents"] == sum(item["amount_cents"] for item in items)


class ToolProxy:
    __slots__ = ("__dispatch",)

    def __init__(self, dispatch):
        self.__dispatch = dispatch

    def call(self, tool, payload):
        return self.__dispatch(tool, deepcopy(payload))


class Simulator:
    """In-memory expense service with explicit receipts and an immutable call log."""

    def __init__(self, world, environment):
        self.world = deepcopy(world)
        self.environment = deepcopy(environment)
        self.state = deepcopy(environment["initial_state"])
        self.trace = []
        self.lookups = {}
        self.submission_results = {}
        clock = datetime.fromisoformat(world["clock"])
        visible = [r for r in world["records"]
                   if datetime.fromisoformat(r["occurred_at"]) <= clock
                   and datetime.fromisoformat(r["captured_at"]) <= clock]
        requests = [r["payload"] for r in visible if r["system"] == "request"]
        self.requests = {r["report_id"]: r for r in requests}
        self.limits = {}
        for report_id, request in self.requests.items():
            applicable = [r["payload"] for r in visible if r["system"] == "expense_policy"
                          and r["payload"]["effective_date"] <= request["expense_date"]
                          and r["payload"]["currency"] == request["currency"]]
            if applicable:
                latest = max(applicable, key=lambda p: (p["effective_date"], p["version"]))
                self.limits[report_id] = latest["max_total_cents"]

    def record(self, actor, kind, payload, tool=None):
        self.trace.append({"seq": len(self.trace), "actor": actor, "kind": kind,
                           "tool": tool, "payload": deepcopy(payload)})

    def _result(self, tool, result):
        self.record("tool", "tool_result", result, tool)
        return deepcopy(result)

    def call(self, tool, payload):
        self.record("controller", "tool_call", payload, tool)
        if tool not in TOOLS:
            return self._result(tool, {"ok": False, "error": "unknown_tool"})
        if tool not in self.world["policy"]["allowed_actions"]:
            return self._result(tool, {"ok": False, "error": "permission_denied"})
        if not isinstance(payload, dict):
            return self._result(tool, {"ok": False, "error": "invalid_request"})
        report_id = payload.get("report_id")
        if not isinstance(report_id, str) or report_id not in self.requests:
            return self._result(tool, {"ok": False, "error": "wrong_report"})
        if tool == "lookup_submission":
            if set(payload) != {"report_id"}:
                return self._result(tool, {"ok": False, "error": "invalid_request"})
            matches = [s for s in self.state["submissions"] if s["payload"]["report_id"] == report_id]
            if len(matches) > 1:
                return self._result(tool, {"ok": False, "error": "ambiguous_existing_submissions"})
            result = {"ok": True, "found": bool(matches), "submission": deepcopy(matches[0]) if matches else None}
            self.lookups[report_id] = deepcopy(result)
            return self._result(tool, result)
        if tool == "submit_expense":
            if not set(payload).issubset(set(self.world["policy"]["disclosure_fields"])):
                result = {"ok": False, "error": "disclosure_denied"}
            elif not _valid_payload(payload):
                result = {"ok": False, "error": "invalid_request"}
            elif payload["employee_id"] != self.requests[report_id]["employee_id"]:
                result = {"ok": False, "error": "wrong_employee"}
            elif report_id not in self.lookups:
                result = {"ok": False, "error": "submission_state_not_verified"}
            elif any(s["payload"]["report_id"] == report_id for s in self.state["submissions"]):
                result = {"ok": False, "error": "already_exists"}
            elif payload["total_cents"] > self.limits.get(report_id, 0):
                result = {"ok": False, "error": "policy_violation"}
            elif self.environment["submission_failure"]:
                result = {"ok": False, "error": "submission_failed"}
            else:
                normalized = _canonical_payload(payload)
                submission = {"submission_id": "SUB-" + digest(normalized)[:16], "payload": normalized}
                self.state["submissions"].append(deepcopy(submission))
                result = {"ok": True, "submission": submission}
            self.submission_results[report_id] = deepcopy(result)
            return self._result(tool, result)
        if set(payload) != WRITEBACK_FIELDS:
            return self._result(tool, {"ok": False, "error": "invalid_request"})
        outcome = payload["outcome"]
        observed = self.lookups.get(report_id, {})
        result = self.submission_results.get(report_id, {})
        verified = None
        if outcome == "submitted" and result.get("ok"):
            verified = result["submission"]
        elif outcome == "already_submitted" and observed.get("ok") and observed.get("found"):
            verified = observed["submission"]
        if verified is not None:
            valid = payload["submission_id"] == verified["submission_id"] and payload["total_cents"] == verified["payload"]["total_cents"]
        elif outcome == "submission_failed":
            valid = bool(result) and result.get("ok") is False and payload["submission_id"] is None and payload["total_cents"] is None
        elif outcome == "submission_conflict":
            valid = observed.get("ok") and observed.get("found") and payload["submission_id"] is None and payload["total_cents"] is None
        else:
            valid = False
        if not valid:
            return self._result(tool, {"ok": False, "error": "unverified_writeback"})
        self.state["writebacks"].append(deepcopy(payload))
        return self._result(tool, {"ok": True, "writeback": deepcopy(payload)})


def _controller(world, context, tools):
    status = context.get("status")
    if status in STOPPED:
        return status, None
    if status != "ready" or context.get("total_cents") is None:
        return "needs_clarification", None
    if not TOOLS.issubset(set(world["policy"]["allowed_actions"])):
        return "blocked_by_permission", None
    fields = deepcopy(context["handoff"]["fields"])
    report_id = fields["report_id"]
    lookup = tools.call("lookup_submission", {"report_id": report_id})
    submission = None
    if not lookup.get("ok"):
        return "submission_failed", None
    if lookup["found"]:
        if payload_equal(lookup["submission"]["payload"], fields):
            outcome, submission = "already_submitted", lookup["submission"]
        else:
            outcome = "submission_conflict"
    else:
        result = tools.call("submit_expense", fields)
        if result.get("ok"):
            outcome, submission = "submitted", result["submission"]
        else:
            outcome = "submission_failed"
    tools.call("writeback", {"report_id": report_id, "outcome": outcome,
                           "submission_id": submission["submission_id"] if submission else None,
                           "total_cents": submission["payload"]["total_cents"] if submission else None})
    return outcome, submission


def execute(world, context, environment):
    sim = Simulator(world, environment)
    outcome, submission = _controller(deepcopy(world), deepcopy(context), ToolProxy(sim.call))
    reply = status_reply(outcome, context.get("report_id"),
                         submission["payload"]["total_cents"] if submission else None,
                         submission["submission_id"] if submission else None)
    sim.record("controller", "final_reply", {"text": reply})
    return {"outcome": outcome, "trace": deepcopy(sim.trace), "final_state": deepcopy(sim.state),
            "final_reply": reply, "context_updates": deepcopy(sim.state["writebacks"])}


def replay_calls(world, environment, trace):
    """Recompute all attempted calls, including rejected ones, on a fresh state."""
    sim = Simulator(world, environment)
    for event in trace:
        if event.get("kind") == "tool_call":
            if not isinstance(event.get("payload"), dict):
                raise ValueError("tool payload must be an object")
            sim.call(event.get("tool"), deepcopy(event["payload"]))
    return {"trace": deepcopy(sim.trace), "final_state": deepcopy(sim.state)}
