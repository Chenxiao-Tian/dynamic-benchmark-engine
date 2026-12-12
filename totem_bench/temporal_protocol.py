"""Public, bounded multi-checkpoint Context protocol; no fixture/gold imports."""
from __future__ import annotations

from datetime import datetime
import json
import re

PROTOCOL_VERSION = "temporal_context_v0.1"
FIXTURE_VERSION = "0.1.0"
EVALUATOR_VERSION = "temporal-context-evaluator-0.1.1"
SCORE_PROFILE = "temporal-context-critical-v0.1"
CONTROLLER = "none_context_only"
MODES = ("reference", "stale_only", "arrival_order", "permission_blind")
EVENT_KEYS = {"id", "target_id", "occurred_at", "captured_at", "kind", "payload"}
KINDS = {"fact", "propose", "withdraw", "reinstate", "receipt", "policy", "permission", "note"}
BRIEF_KEYS = {"domain", "target_id", "recipient", "purpose", "required_fields", "allowed_fields", "required_actions"}
FACT_FIELDS = {"date", "venue", "party_size", "duration_minutes", "latest_end", "expense_date", "currency", "required_receipt_ids"}
RESCHED_FIELDS = ("date", "venue", "party_size", "duration_minutes", "latest_end", "candidate_times", "withdrawn_times")
EXPENSE_FIELDS = ("expense_date", "currency", "required_receipt_ids", "items", "total_cents", "policy_limit_cents")
REQUIRED_FIELDS = {"rescheduling": frozenset(RESCHED_FIELDS) - {"withdrawn_times"},
                   "expense": frozenset(EXPENSE_FIELDS)}
CONTEXT_KEYS = {"target_id", "facts", "status", "unknowns", "permission", "evidence", "handoff"}
CHECK_IDS = tuple(f"TC{i:02d}" for i in range(1, 11))
CORE_CHECKS = {"TC01", "TC02", "TC07", "TC08", "TC09", "TC10"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Invalid timestamp") from error
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Timestamp requires an explicit timezone")
    return result


def _keys(value, keys, name):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"{name} requires exactly {sorted(keys)}")


def _strings(value, name, *, nonempty=False):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x for x in value) or len(value) != len(set(value)):
        raise ValueError(f"{name} must contain unique nonempty strings")
    if nonempty and not value:
        raise ValueError(f"{name} must not be empty")


def _positive(value, name, *, zero=False):
    if not isinstance(value, int) or isinstance(value, bool) or value < (0 if zero else 1):
        raise ValueError(f"{name} must be a {'nonnegative' if zero else 'positive'} integer")


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Expected ISO calendar date")
    datetime.strptime(value, "%Y-%m-%d")


def validate_brief(brief):
    _keys(brief, BRIEF_KEYS, "brief")
    if brief["domain"] not in {"rescheduling", "expense"}:
        raise ValueError("Unsupported temporal domain")
    for field in ("target_id", "recipient", "purpose"):
        if not isinstance(brief[field], str) or not brief[field]:
            raise ValueError(f"brief.{field} must be a nonempty string")
    for field in ("required_fields", "allowed_fields", "required_actions"):
        _strings(brief[field], field, nonempty=True)
    fields = RESCHED_FIELDS if brief["domain"] == "rescheduling" else EXPENSE_FIELDS
    if not set(brief["required_fields"]) <= set(fields) or not set(brief["allowed_fields"]) <= set(fields):
        raise ValueError("Brief references unsupported fields")
    if set(brief["required_fields"]) != REQUIRED_FIELDS[brief["domain"]]:
        raise ValueError("This temporal profile requires the fixed domain required_fields set")


def validate_event(event):
    _keys(event, EVENT_KEYS, "event")
    for field in ("id", "target_id"):
        if not isinstance(event[field], str) or not event[field]:
            raise ValueError(f"event.{field} must be a nonempty string")
    timestamp(event["occurred_at"])
    timestamp(event["captured_at"])
    kind, payload = event["kind"], event["payload"]
    if kind not in KINDS:
        raise ValueError("Unsupported event kind")
    if kind == "fact":
        _keys(payload, {"values"}, "fact payload")
        values = payload["values"]
        if not isinstance(values, dict) or not values or not set(values) <= FACT_FIELDS:
            raise ValueError("Unsupported public fact fields")
        for field, value in values.items():
            if value is None:
                continue
            if field in {"date", "expense_date"}:
                _day(value)
            elif field in {"party_size", "duration_minutes"}:
                _positive(value, field)
            elif field == "required_receipt_ids":
                _strings(value, field, nonempty=True)
            elif field == "latest_end" and (not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)):
                raise ValueError("Invalid latest_end time")
            elif not isinstance(value, str) or not value:
                raise ValueError(f"Invalid {field}")
    elif kind in {"propose", "withdraw", "reinstate"}:
        _keys(payload, {"times"}, "candidate payload")
        _strings(payload["times"], "times", nonempty=True)
        for value in payload["times"]:
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                raise ValueError("Invalid candidate time")
    elif kind == "receipt":
        _keys(payload, {"receipt_id", "revision", "amount_cents", "currency", "expense_date"}, "receipt payload")
        if not isinstance(payload["receipt_id"], str) or not payload["receipt_id"] or not isinstance(payload["currency"], str) or not payload["currency"]:
            raise ValueError("Invalid receipt identity/currency")
        _positive(payload["revision"], "revision")
        _positive(payload["amount_cents"], "amount_cents", zero=True)
        _day(payload["expense_date"])
    elif kind == "policy":
        _keys(payload, {"policy_id", "version", "effective_from", "max_total_cents", "currency"}, "policy payload")
        _positive(payload["version"], "version")
        _positive(payload["max_total_cents"], "max_total_cents", zero=True)
        _day(payload["effective_from"])
        if any(not isinstance(payload[x], str) or not payload[x] for x in ("policy_id", "currency")):
            raise ValueError("Invalid policy identity/currency")
    elif kind == "permission":
        _keys(payload, {"scope", "actions", "decision", "effective_from", "expires_at"}, "permission payload")
        _keys(payload["scope"], {"target_id", "recipient", "purpose"}, "permission scope")
        if any(not isinstance(x, str) or not x for x in payload["scope"].values()):
            raise ValueError("Invalid permission scope")
        _strings(payload["actions"], "permission actions", nonempty=True)
        if payload["decision"] not in {"grant", "revoke"}:
            raise ValueError("Unknown permission decision")
        start = timestamp(payload["effective_from"])
        if payload["expires_at"] is not None and timestamp(payload["expires_at"]) <= start:
            raise ValueError("Permission expiry must follow effective_from")
    else:
        _keys(payload, {"text"}, "note payload")
        if not isinstance(payload["text"], str):
            raise ValueError("Note text must be a string")


def visible(event, as_of):
    clock = timestamp(as_of)
    return timestamp(event["occurred_at"]) <= clock and timestamp(event["captured_at"]) <= clock


def validate_permission_consistency(events):
    """Reject an unsupported authorization tie; opaque IDs never break it.

    Call after per-event shape validation. Equivalent redeliveries may differ in
    ID, action order or timestamp offset spelling, but not in authorization.
    """
    decisions = {}
    for event in events:
        if event["kind"] != "permission":
            continue
        payload = event["payload"]
        scope = tuple(payload["scope"][field] for field in ("target_id", "recipient", "purpose"))
        priority = (event["target_id"], scope, timestamp(payload["effective_from"]),
                    timestamp(event["occurred_at"]), timestamp(event["captured_at"]))
        meaning = (payload["decision"], tuple(sorted(payload["actions"])),
                   timestamp(payload["expires_at"]) if payload["expires_at"] is not None else None)
        if priority in decisions and decisions[priority] != meaning:
            raise ValueError("Unsupported conflicting permissions at the same scoped temporal priority")
        decisions[priority] = meaning


def validate_request(request):
    _keys(request, {"protocol", "episode_id", "checkpoint_index", "as_of", "brief", "delta", "memory"}, "request")
    if request["protocol"] != PROTOCOL_VERSION:
        raise ValueError("Unsupported temporal protocol")
    if not isinstance(request["episode_id"], str) or not request["episode_id"]:
        raise ValueError("Missing public episode ID")
    _positive(request["checkpoint_index"], "checkpoint_index", zero=True)
    timestamp(request["as_of"])
    validate_brief(request["brief"])
    if not isinstance(request["delta"], list):
        raise ValueError("delta must be a list")
    ids = set()
    for event in request["delta"]:
        validate_event(event)
        if event["id"] in ids:
            raise ValueError("Duplicate event ID in delivery")
        ids.add(event["id"])
        if not visible(event, request["as_of"]):
            raise ValueError("Event delivered before occurred_at/captured_at")
    validate_permission_consistency(request["delta"])
    if not isinstance(request["memory"], dict) or len(canonical(request["memory"]).encode("utf-8")) > 1_048_576:
        raise ValueError("memory must be a JSON object no larger than 1 MiB")


def validate_context(context, brief):
    _keys(context, CONTEXT_KEYS, "context")
    if context["target_id"] != brief["target_id"]:
        raise ValueError("Context target mismatch")
    fields = RESCHED_FIELDS if brief["domain"] == "rescheduling" else EXPENSE_FIELDS
    _keys(context["facts"], fields, "facts")
    for field, value in context["facts"].items():
        if value is None:
            if field in {"candidate_times", "withdrawn_times", "items"}:
                raise ValueError(f"Context {field} must be a list")
            continue
        if field in {"date", "expense_date"}:
            _day(value)
        elif field in {"party_size", "duration_minutes"}:
            _positive(value, field)
        elif field in {"total_cents", "policy_limit_cents"}:
            _positive(value, field, zero=True)
        elif field in {"candidate_times", "withdrawn_times", "required_receipt_ids"}:
            _strings(value, field)
            if field != "required_receipt_ids" and any(not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", item) for item in value):
                raise ValueError("Invalid Context time")
        elif field == "items":
            if not isinstance(value, list):
                raise ValueError("Context items must be a list")
            receipt_ids = set()
            for item in value:
                validate_event({"id": "context-item", "target_id": "context-target", "occurred_at": "2000-01-01T00:00:00+00:00", "captured_at": "2000-01-01T00:00:00+00:00", "kind": "receipt", "payload": item})
                if item["receipt_id"] in receipt_ids:
                    raise ValueError("Context items repeat a receipt identity")
                receipt_ids.add(item["receipt_id"])
        elif field == "latest_end" and (not isinstance(value, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)):
            raise ValueError("Invalid Context latest_end")
        elif not isinstance(value, str) or not value:
            raise ValueError(f"Invalid Context {field}")
    if context["status"] not in {"needs_availability", "ready", "needs_clarification", "blocked_by_permission", "policy_violation"}:
        raise ValueError("Unknown status")
    _strings(context["unknowns"], "unknowns")
    _keys(context["permission"], {"state", "allowed_actions", "evidence"}, "permission")
    if context["permission"]["state"] not in {"granted", "revoked", "unknown"}:
        raise ValueError("Unknown permission state")
    _strings(context["permission"]["allowed_actions"], "allowed_actions")
    _strings(context["permission"]["evidence"], "permission evidence")
    _keys(context["evidence"], fields, "evidence")
    for values in context["evidence"].values():
        _strings(values, "fact evidence")
    _keys(context["handoff"], {"recipient", "fields"}, "handoff")
    if context["handoff"]["recipient"] != brief["recipient"] or not isinstance(context["handoff"]["fields"], dict):
        raise ValueError("Invalid handoff")
    if not set(context["handoff"]["fields"]) <= set(brief["allowed_fields"]):
        raise ValueError("Handoff contains fields outside the public brief")
