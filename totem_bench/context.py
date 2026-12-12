"""Candidate-side deterministic fixture interpreters.

These are transparent engineering controls, not a deployed Totem implementation
or a general natural-language model. This module has no access to generator,
gold, simulator inventory or private scenario metadata.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re


MODES = ("reference", "native_calendar", "latest_message")
_WRITES = {"reschedule", "update_calendar", "notify", "writeback"}
_TIME = re.compile(r"\b(?:[01]\d|2[0-3]):[0-5]\d\b")
_DATE_CHANGE = re.compile(r"日期改为\s*(\d{4}-\d{2}-\d{2})。?")
_CONSTRAINT = re.compile(
    r"地点仍为(.+?)，人数\s*(\d+)\s*人，持续\s*(\d+)\s*分钟，最晚\s*([0-2]\d:[0-5]\d)\s*结束。?"
)


def _dt(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Source timestamps must include a timezone")
    return result


def _minutes(value: str) -> int:
    h, m = map(int, value.split(":"))
    return 60 * h + m


def _visible(world: dict) -> list[dict]:
    now = _dt(world["clock"])
    records = [
        deepcopy(record) for record in world["records"]
        if _dt(record["occurred_at"]) <= now and _dt(record["captured_at"]) <= now
    ]
    return sorted(records, key=lambda r: (_dt(r["occurred_at"]), _dt(r["captured_at"]), r["id"]))


def build_context(world: dict, mode: str = "reference") -> dict:
    """Interpret source-native fields and explicit chat text visible at clock.

    ``native_calendar`` deliberately retains native calendar state.
    ``latest_message`` deliberately reads only the latest relevant chat message.
    These controls expose failure modes; they do not estimate real RAG quality.
    """
    if mode not in MODES:
        raise ValueError(f"Unknown context adapter: {mode}")
    records = _visible(world)
    calendars = [r for r in records if r["system"] == "calendar"]
    if len(calendars) != 1:
        raise ValueError("Fixture interpreter requires one target calendar record")
    calendar_record = calendars[0]
    cal = calendar_record["payload"]
    booking_records = [
        r for r in records if r["system"] == "booking"
        and r["payload"].get("id") == cal["reservation_id"]
        and r["payload"].get("calendar_id") == cal["id"]
        and r["payload"].get("thread_id") == cal["thread_id"]
    ]
    if len(booking_records) != 1:
        raise ValueError("Could not link a unique booking to the calendar")
    booking_record = booking_records[0]
    booking = booking_record["payload"]
    native_refs = [calendar_record["id"], booking_record["id"]]
    evidence = {
        "event": native_refs[:], "current": native_refs[:], "date": [],
        "candidate_times": [], "withdrawn_times": [],
        "venue": [calendar_record["id"]], "party_size": [calendar_record["id"]],
        "duration_minutes": [calendar_record["id"]], "latest_end": [calendar_record["id"]],
    }
    date = None
    active: set[str] = set()
    withdrawn: dict[str, str] = {}
    venue = cal["venue"]
    party = cal["party_size"]
    duration = _minutes(cal["end"]) - _minutes(cal["start"])
    latest_end = cal["end"]
    chats = [r for r in records if r["system"] == "chat" and r["payload"].get("thread_id") == cal["thread_id"]]
    chosen_chats = chats if mode == "reference" else chats[-1:] if mode == "latest_message" else []
    if mode == "native_calendar":
        date, active = cal["date"], {cal["start"]}
        evidence["date"] = [calendar_record["id"]]
        evidence["candidate_times"] = [calendar_record["id"]]
    elif mode == "latest_message":
        # Intentionally fragile engineering control: native fallbacks plus one message.
        date, active = cal["date"], {cal["start"]}
        evidence["date"] = [calendar_record["id"]]
        evidence["candidate_times"] = [calendar_record["id"]]

    for record in chosen_chats:
        msg, sid = record["payload"].get("text", ""), record["id"]
        # Parse complete controlled speech acts, not substrings of a venue or
        # another field. In particular a venue can literally contain a date.
        match = _DATE_CHANGE.fullmatch(msg.strip())
        if match:
            date = match.group(1)
            datetime.strptime(date, "%Y-%m-%d")
            evidence["date"] = [sid]
        match = _CONSTRAINT.fullmatch(msg.strip())
        if match:
            venue, party, duration, latest_end = match.group(1), int(match.group(2)), int(match.group(3)), match.group(4)
            for field in ("venue", "party_size", "duration_minutes", "latest_end"):
                evidence[field] = [sid]
        if mode == "latest_message":
            # It ignores the speech act (withdrawal vs confirmation) by design.
            times = _TIME.findall(msg)
            if times:
                active = set(times)
                evidence["candidate_times"] = [sid]
            continue
        if msg.startswith("候选时间："):
            active = set(_TIME.findall(msg.split("；", 1)[0]))
            withdrawn.clear()
            evidence["candidate_times"] = [sid]
        match = re.match(r"撤回\s*([0-2]\d:[0-5]\d)；", msg)
        if match:
            slot = match.group(1)
            active.discard(slot)
            withdrawn[slot] = sid
            evidence["candidate_times"].append(sid)
        match = re.match(r"重新确认\s*([0-2]\d:[0-5]\d)，", msg)
        if match:
            slot = match.group(1)
            active.add(slot)
            withdrawn.pop(slot, None)
            evidence["candidate_times"].append(sid)

    evidence["withdrawn_times"] = list(dict.fromkeys(withdrawn.values()))
    unknowns = ["availability"]
    if date is None:
        unknowns.append("date")
    if not active:
        unknowns.append("candidate_times")
    policy = world["policy"]
    if date is None or not active:
        status = "needs_clarification"
    elif not _WRITES.issubset(set(policy["allowed_actions"])):
        status = "blocked_by_permission"
    else:
        status = "needs_availability"
    context = {
        "event": {"thread_id": cal["thread_id"], "calendar_id": cal["id"], "reservation_id": booking["id"]},
        "date": date, "candidate_times": sorted(active), "withdrawn_times": sorted(withdrawn),
        "venue": venue, "party_size": party, "duration_minutes": duration, "latest_end": latest_end,
        "current": {"date": booking["date"], "start": booking["start"], "calendar_end": cal["end"], "reservation_status": booking["status"]},
        "status": status, "unknowns": unknowns, "evidence": evidence,
    }
    fields = {"reservation_id": booking["id"], **{k: deepcopy(context[k]) for k in ("date", "candidate_times", "venue", "party_size", "duration_minutes", "latest_end")}}
    context["handoff"] = {
        "recipient": policy["recipient"],
        "fields": {key: value for key, value in fields.items() if key in policy["disclosure_fields"]},
    }
    return context
