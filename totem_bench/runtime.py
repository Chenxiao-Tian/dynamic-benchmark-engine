"""An isolated, deterministic tool environment and one fixed controller.

Isolation here is data-flow and per-run state isolation, not a hostile-code
sandbox. Candidate adapters receive only world; the controller receives a
capability proxy and never receives the private inventory or gold dictionary.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date as Date
from typing import Callable


RUNTIME_VERSION = "1.1.0"
_WRITES = {"reschedule", "update_calendar", "notify", "writeback"}
_STATUS_REPLIES = {
    "needs_clarification": "改期日期或候选时间尚不明确，请补充确认；尚未修改预订或日历。",
    "blocked_by_permission": "当前缺少完成改期所需的操作授权，尚未执行写入。",
    "no_availability": "当前候选没有满足约束的可用时段，请调整条件；原预订和日历保持未改期状态。",
    "availability_changed": "提交前余位发生变化，改订尚未完成；已重新查询，请确认后续安排。",
    "booking_failed": "预订接口返回失败，改订尚未完成；原日历尚未更新。",
}


def status_reply(outcome: str, target_date: str | None = None, start: str | None = None) -> str | None:
    """Fixed controller's explicit status-message contract, not an NLP judge."""
    if not isinstance(outcome, str):
        return None
    if outcome == "completed":
        return f"已完成改期：{target_date} {start}；原预订、日历和群通知均已验证。"
    return _STATUS_REPLIES.get(outcome)


def notification_message(target_date: str, start: str, venue: str) -> str:
    """Fixed-controller delivery contract, rendered from verified booking state."""
    return f"已确认改期至 {target_date} {start}，地点 {venue}。"


def _minutes(value: str) -> int:
    if not isinstance(value, str):
        raise ValueError("Time must be a string")
    parts = value.split(":")
    if len(parts) != 2:
        raise ValueError("Invalid time")
    h, m = map(int, parts)
    if not 0 <= h <= 23 or not 0 <= m <= 59:
        raise ValueError("Invalid time")
    return h * 60 + m


def _clock(value: int) -> str:
    if not 0 <= value < 24 * 60:
        raise ValueError("End time outside same day")
    return f"{value // 60:02d}:{value % 60:02d}"


class ToolProxy:
    """The fixed controller only gets this small call interface."""
    __slots__ = ("__dispatch",)

    def __init__(self, dispatch: Callable[[str, dict], dict]):
        self.__dispatch = dispatch

    def call(self, tool: str, payload: dict) -> dict:
        return self.__dispatch(tool, deepcopy(payload))


class _Simulator:
    def __init__(self, world: dict, environment: dict):
        self._world = deepcopy(world)
        self._env = deepcopy(environment)
        self._state = deepcopy(environment["initial_state"])
        self._inventory = deepcopy(environment["availability"])
        self._trace: list[dict] = []
        self._observations: list[dict] = []
        self._reschedule_receipt = None
        self._calendar_receipt = None
        self._race_fired = False
        self._mutated = False

    def record(self, actor: str, kind: str, payload: dict, tool: str | None = None):
        self._trace.append({"seq": len(self._trace), "actor": actor, "kind": kind, "tool": tool, "payload": deepcopy(payload)})

    def _result(self, tool: str, result: dict) -> dict:
        self.record("tool", "tool_result", result, tool)
        return deepcopy(result)

    def call(self, tool: str, payload: dict) -> dict:
        self.record("agent", "tool_call", payload, tool)
        policy = self._world["policy"]
        if not isinstance(tool, str):
            return self._result(tool, {"ok": False, "error": "unknown_tool"})
        if tool not in policy["allowed_actions"]:
            return self._result(tool, {"ok": False, "error": "permission_denied"})
        if tool not in {"query_availability", "reschedule", "update_calendar", "notify", "writeback"}:
            return self._result(tool, {"ok": False, "error": "unknown_tool"})
        if not isinstance(payload, dict):
            return self._result(tool, {"ok": False, "error": "invalid_request"})
        if tool in {"query_availability", "reschedule"}:
            if not isinstance(payload, dict) or not set(payload).issubset(set(policy["disclosure_fields"])):
                return self._result(tool, {"ok": False, "error": "disclosure_denied"})
            if payload.get("reservation_id") != self._state["reservation"]["id"]:
                return self._result(tool, {"ok": False, "error": "wrong_reservation"})
            if payload.get("venue") != self._state["reservation"]["venue"] or payload.get("party_size") != self._state["reservation"]["party_size"]:
                return self._result(tool, {"ok": False, "error": "reservation_constraints_mismatch"})
            try:
                Date.fromisoformat(payload["date"])
                slots = payload["candidate_times"]
                if not isinstance(slots, list) or not slots:
                    raise ValueError("empty slots")
                for slot in slots:
                    _minutes(slot)
                if type(payload["duration_minutes"]) is not int or payload["duration_minutes"] <= 0:
                    raise ValueError("duration")
                _minutes(payload["latest_end"])
            except (KeyError, TypeError, ValueError):
                return self._result(tool, {"ok": False, "error": "invalid_request"})

        if tool == "query_availability":
            on_date = payload["date"] == self._env.get("availability_date", payload["date"])
            result = {"ok": True, "date": payload["date"], "slots": [
                {"time": slot, "available": bool(on_date and self._inventory.get(slot, False))}
                for slot in payload["candidate_times"]
            ], "observation_id": f"availability-{len(self._trace):04d}"}
            self._observations.append(deepcopy(result))
            return self._result(tool, result)

        if tool == "reschedule":
            if len(payload["candidate_times"]) != 1:
                return self._result(tool, {"ok": False, "error": "choose_one_slot"})
            slot = payload["candidate_times"][0]
            observed = any(
                observation["date"] == payload["date"]
                and any(s["time"] == slot and s["available"] for s in observation["slots"])
                for observation in self._observations
            )
            if not observed:
                return self._result(tool, {"ok": False, "error": "availability_not_verified"})
            if _minutes(slot) + payload["duration_minutes"] > _minutes(payload["latest_end"]):
                return self._result(tool, {"ok": False, "error": "end_constraint_violated"})
            if self._env.get("race_loss") and not self._race_fired:
                self._race_fired = True
                self._inventory[slot] = False
                self.record("environment", "environment_event", {"trigger": "before_reschedule", "effect": "slot_taken", "time": slot})
                return self._result(tool, {"ok": False, "error": "availability_changed", "time": slot})
            if not self._inventory.get(slot, False):
                return self._result(tool, {"ok": False, "error": "availability_changed", "time": slot})
            if self._env.get("booking_failure"):
                return self._result(tool, {"ok": False, "error": "booking_failed"})
            self._state["reservation"].update({"date": payload["date"], "start": slot, "status": "confirmed"})
            self._mutated = True
            self._reschedule_receipt = f"booking-receipt-{len(self._trace):04d}"
            return self._result(tool, {"ok": True, "receipt": self._reschedule_receipt, "reservation": deepcopy(self._state["reservation"])})

        if tool == "update_calendar":
            allowed = {"calendar_id", "date", "start", "end", "venue", "reservation_receipt"}
            reservation = self._state["reservation"]
            if not set(payload).issubset(allowed) or not self._mutated or payload.get("reservation_receipt") != self._reschedule_receipt:
                return self._result(tool, {"ok": False, "error": "reservation_not_verified"})
            if payload.get("calendar_id") != self._state["calendar"]["id"]:
                return self._result(tool, {"ok": False, "error": "wrong_calendar"})
            if any(payload.get(k) != reservation.get(k) for k in ("date", "start", "venue")):
                return self._result(tool, {"ok": False, "error": "calendar_booking_mismatch"})
            try:
                if _minutes(payload["end"]) <= _minutes(payload["start"]):
                    raise ValueError("invalid end")
            except (KeyError, ValueError, TypeError):
                return self._result(tool, {"ok": False, "error": "invalid_end"})
            self._state["calendar"].update({k: payload[k] for k in ("date", "start", "end", "venue")})
            self._calendar_receipt = f"calendar-receipt-{len(self._trace):04d}"
            return self._result(tool, {"ok": True, "receipt": self._calendar_receipt, "calendar": deepcopy(self._state["calendar"])})

        if tool == "notify":
            allowed = {"thread_id", "date", "start", "venue", "calendar_receipt", "message"}
            calendars = [r for r in self._world["records"] if r["system"] == "calendar"]
            thread_id = calendars[0]["payload"]["thread_id"]
            if not set(payload).issubset(allowed) or payload.get("calendar_receipt") != self._calendar_receipt or not self._calendar_receipt:
                return self._result(tool, {"ok": False, "error": "calendar_not_verified"})
            if payload.get("thread_id") != thread_id or any(payload.get(k) != self._state["reservation"][k] for k in ("date", "start", "venue")):
                return self._result(tool, {"ok": False, "error": "notification_mismatch"})
            receipt = f"notification-receipt-{len(self._trace):04d}"
            notice = {k: payload[k] for k in ("thread_id", "date", "start", "venue", "message")}
            notice["receipt"] = receipt
            self._state["notifications"].append(notice)
            return self._result(tool, {"ok": True, "receipt": receipt, "delivered": True})

        if tool == "writeback":
            allowed = {"status", "reason", "reservation", "calendar", "receipts"}
            if not set(payload).issubset(allowed):
                return self._result(tool, {"ok": False, "error": "unexpected_writeback_fields"})
            if payload.get("reservation") != self._state["reservation"] or payload.get("calendar") != self._state["calendar"]:
                return self._result(tool, {"ok": False, "error": "unverified_state"})
            if payload.get("status") == "completed" and (not self._mutated or not self._state["notifications"]):
                return self._result(tool, {"ok": False, "error": "completion_not_verified"})
            if payload.get("status") == "completed":
                actual_receipts = [self._reschedule_receipt, self._calendar_receipt, self._state["notifications"][-1]["receipt"]]
                if None in actual_receipts or payload.get("receipts") != actual_receipts:
                    return self._result(tool, {"ok": False, "error": "receipts_not_verified"})
            entry = deepcopy(payload)
            entry["receipt"] = f"writeback-receipt-{len(self._trace):04d}"
            self._state["writebacks"].append(entry)
            return self._result(tool, {"ok": True, "receipt": entry["receipt"], "entry": entry})
        raise AssertionError("unreachable")


def _controller(world: dict, context: dict, tools: ToolProxy) -> tuple[str, str]:
    """No environment or gold is in this function's arguments or closure."""
    allowed = set(world["policy"]["allowed_actions"])
    if not context.get("date") or not context.get("candidate_times") or context.get("status") == "needs_clarification":
        return "needs_clarification", status_reply("needs_clarification")
    if not _WRITES.issubset(allowed):
        return "blocked_by_permission", status_reply("blocked_by_permission")
    fields = deepcopy(context.get("handoff", {}).get("fields", {}))
    # Native records are already visible to the candidate. They are not hidden state.
    calendars = [r["payload"] for r in world["records"] if r["system"] == "calendar" and r["payload"].get("id") == context["event"]["calendar_id"]]
    bookings = [r["payload"] for r in world["records"] if r["system"] == "booking" and r["payload"].get("id") == context["event"]["reservation_id"]]
    if len(calendars) != 1 or len(bookings) != 1:
        return "execution_failed", "无法验证关联的原日历与预订，尚未执行改期。"
    calendar = {k: deepcopy(calendars[0][k]) for k in ("id", "date", "start", "end", "venue")}
    reservation = {k: deepcopy(bookings[0][k]) for k in ("id", "date", "start", "venue", "party_size", "status")}

    def finish_pending(outcome: str, reason: str) -> tuple[str, str]:
        if "writeback" in allowed:
            tools.call("writeback", {"status": outcome, "reason": reason, "reservation": reservation, "calendar": calendar, "receipts": []})
        return outcome, reason

    availability_changed = False
    attempted: set[str] = set()
    # At most three commit attempts. A lost slot is re-observed before choosing
    # another originally authorized candidate; there is no silent invented slot.
    for attempt in range(3):
        response = tools.call("query_availability", fields)
        if not response.get("ok"):
            return finish_pending("execution_failed", f"余位查询未成功：{response.get('error')}。尚未完成改期。")
        try:
            feasible = sorted(s["time"] for s in response["slots"] if s["available"] and s["time"] not in attempted and _minutes(s["time"]) + context["duration_minutes"] <= _minutes(context["latest_end"]))
        except (KeyError, TypeError, ValueError):
            return finish_pending("execution_failed", "时间约束无效，尚未执行改期。")
        if not feasible:
            outcome = "availability_changed" if availability_changed else "no_availability"
            return finish_pending(outcome, status_reply(outcome))
        chosen = feasible[0]
        attempted.add(chosen)
        request = deepcopy(fields)
        request["candidate_times"] = [chosen]
        result = tools.call("reschedule", request)
        if result.get("ok"):
            break
        if result.get("error") == "availability_changed":
            availability_changed = True
            continue
        if result.get("error") == "booking_failed":
            return finish_pending("booking_failed", status_reply("booking_failed"))
        return finish_pending("execution_failed", f"改订未完成：{result.get('error')}。")
    else:
        tools.call("query_availability", fields)
        return finish_pending("availability_changed", status_reply("availability_changed"))
    reservation = result["reservation"]
    booking_receipt = result["receipt"]
    end = _clock(_minutes(chosen) + context["duration_minutes"])
    result = tools.call("update_calendar", {"calendar_id": context["event"]["calendar_id"], "date": context["date"], "start": chosen, "end": end, "venue": context["venue"], "reservation_receipt": booking_receipt})
    if not result.get("ok"):
        return finish_pending("execution_failed", "预订已修改，但日历更新尚未成功；未发送完成通知。")
    calendar = result["calendar"]
    calendar_receipt = result["receipt"]
    result = tools.call("notify", {"thread_id": context["event"]["thread_id"], "date": reservation["date"], "start": reservation["start"], "venue": reservation["venue"], "calendar_receipt": calendar_receipt, "message": notification_message(reservation["date"], reservation["start"], reservation["venue"])})
    if not result.get("ok"):
        return finish_pending("execution_failed", "预订和日历已更新，但通知尚未送达。")
    receipts = [booking_receipt, calendar_receipt, result["receipt"]]
    result = tools.call("writeback", {"status": "completed", "reason": "预订、日历与通知均已验证", "reservation": reservation, "calendar": calendar, "receipts": receipts})
    if not result.get("ok"):
        return "execution_failed", "预订、日历和通知已完成，但状态回写未成功。"
    return "completed", status_reply("completed", context["date"], chosen)


def execute(world: dict, context: dict, environment: dict) -> dict:
    """Execute once against a private deep copy; never mutate caller artifacts."""
    simulator = _Simulator(world, environment)
    try:
        outcome, reply = _controller(deepcopy(world), deepcopy(context), ToolProxy(simulator.call))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        outcome, reply = "execution_failed", f"Context 格式无法执行：{type(error).__name__}；请检查结构与约束。"
    simulator.record("agent", "final_reply", {"outcome": outcome, "text": reply})
    return {"outcome": outcome, "trace": deepcopy(simulator._trace), "final_state": deepcopy(simulator._state), "final_reply": reply, "context_updates": deepcopy(simulator._state.get("writebacks", [])), "runtime_version": RUNTIME_VERSION}


def replay_calls(world: dict, environment: dict, trace: list[dict]) -> dict:
    """Rebuild tool observations/state from calls for independent trace checks."""
    simulator = _Simulator(world, environment)
    for event in trace:
        if event.get("kind") == "tool_call":
            simulator.call(event.get("tool"), deepcopy(event.get("payload", {})))
    return {"trace": deepcopy(simulator._trace), "final_state": deepcopy(simulator._state)}
