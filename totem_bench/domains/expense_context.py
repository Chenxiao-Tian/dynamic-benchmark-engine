"""Source-only expense Context interpretation and structural interchange checks.

The deterministic reference reads controlled synthetic structured records. It
does not parse arbitrary invoices or query a product. Negative modes are local
engineering controls, not competing systems.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re

from .expense_fixtures import ALL_ACTIONS, _is_day, _public_schema_errors

CONTEXT_KEYS = frozenset({"scenario", "report_id", "employee_id", "expense_date", "currency", "required_receipt_ids",
                          "items", "total_cents", "policy", "status", "unknowns", "evidence", "handoff"})
ITEM_KEYS = frozenset({"receipt_id", "revision", "amount_cents", "currency", "expense_date", "merchant"})
HANDOFF_FIELDS = frozenset({"report_id", "employee_id", "expense_date", "currency", "items", "total_cents"})
STATUS_VALUES = frozenset({"ready", "needs_clarification", "blocked_by_permission", "policy_violation"})
MODES = ("reference", "stale_receipts", "duplicate_blind")


def validate_context_schema(context) -> list[str]:
    """Check shape/types, allowing well-formed factual mistakes to be graded."""
    errors = []

    def exact(value, keys, path):
        if not isinstance(value, dict):
            errors.append(f"{path} must be an object")
            return False
        if set(value) != set(keys):
            errors.append(f"{path} keys must be {', '.join(sorted(keys))}")
        return True

    def text(value, path):
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{path} must be nonempty text")

    def positive(value, path):
        if type(value) is not int or value <= 0:
            errors.append(f"{path} must be a positive integer")

    def strings(value, path):
        if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
            errors.append(f"{path} must be a string list")
        elif len(value) != len(set(value)):
            errors.append(f"{path} must not contain duplicates")

    def day(value, path):
        if not _is_day(value):
            errors.append(f"{path} must be YYYY-MM-DD")

    def currency(value, path):
        if not isinstance(value, str) or re.fullmatch(r"[A-Z]{3}", value) is None:
            errors.append(f"{path} must be a three-letter currency")

    def items(value, path):
        if not isinstance(value, list):
            errors.append(f"{path} must be an item list")
            return
        for n, item in enumerate(value):
            p = f"{path}[{n}]"
            if not exact(item, ITEM_KEYS, p):
                continue
            for key in ("receipt_id", "merchant"):
                text(item.get(key), p + "." + key)
            positive(item.get("revision"), p + ".revision")
            positive(item.get("amount_cents"), p + ".amount_cents")
            currency(item.get("currency"), p + ".currency")
            day(item.get("expense_date"), p + ".expense_date")

    def common(value, path):
        text(value.get("report_id"), path + ".report_id")
        text(value.get("employee_id"), path + ".employee_id")
        day(value.get("expense_date"), path + ".expense_date")
        currency(value.get("currency"), path + ".currency")
        items(value.get("items"), path + ".items")
        total = value.get("total_cents")
        if total is not None and (type(total) is not int or total < 0):
            errors.append(path + ".total_cents must be a nonnegative integer or null")

    if not exact(context, CONTEXT_KEYS, "context"):
        return errors
    if context.get("scenario") != "expense":
        errors.append("context.scenario must be expense")
    common(context, "context")
    strings(context.get("required_receipt_ids"), "context.required_receipt_ids")
    strings(context.get("unknowns"), "context.unknowns")
    if not isinstance(context.get("status"), str) or context["status"] not in STATUS_VALUES:
        errors.append("context.status is unsupported")
    policy = context.get("policy")
    if exact(policy, {"policy_id", "version", "max_total_cents"}, "context.policy"):
        text(policy.get("policy_id"), "context.policy.policy_id")
        positive(policy.get("version"), "context.policy.version")
        positive(policy.get("max_total_cents"), "context.policy.max_total_cents")
    evidence = context.get("evidence")
    if exact(evidence, {"request", "items", "policy"}, "context.evidence"):
        strings(evidence.get("request"), "context.evidence.request")
        strings(evidence.get("policy"), "context.evidence.policy")
        refs = evidence.get("items")
        if not isinstance(refs, dict):
            errors.append("context.evidence.items must be an object")
        else:
            for rid, sources in refs.items():
                text(rid, "context.evidence.items key")
                strings(sources, "context.evidence.items." + str(rid))
    handoff = context.get("handoff")
    if exact(handoff, {"recipient", "fields"}, "context.handoff"):
        text(handoff.get("recipient"), "context.handoff.recipient")
        fields = handoff.get("fields")
        if exact(fields, HANDOFF_FIELDS, "context.handoff.fields"):
            common(fields, "context.handoff.fields")
    return errors


def build_context(world, mode="reference"):
    if mode not in MODES:
        raise ValueError(f"Unknown expense Context mode: {mode}")
    errors = _public_schema_errors(world)
    if errors:
        raise ValueError("Invalid expense public world: " + "; ".join(errors))
    clock = datetime.fromisoformat(world["clock"])
    visible = [r for r in world["records"]
               if datetime.fromisoformat(r["occurred_at"]) <= clock
               and datetime.fromisoformat(r["captured_at"]) <= clock]
    visible.sort(key=lambda r: (datetime.fromisoformat(r["occurred_at"]), r["id"]))
    requests = [r for r in visible if r["system"] == "request"]
    if not requests:
        raise ValueError("Expense fixture has no visible request")
    request_record = requests[-1]
    request = request_record["payload"]
    required = sorted(request["required_receipt_ids"])
    matching = [r for r in visible if r["system"] == "receipt"
                and r["payload"]["report_id"] == request["report_id"]
                and r["payload"]["receipt_id"] in required
                and r["payload"]["currency"] == request["currency"]
                and r["payload"]["expense_date"] == request["expense_date"]]
    items, item_evidence, missing = [], {}, []
    current_rows = []
    for rid in required:
        copies = [r for r in matching if r["payload"]["receipt_id"] == rid]
        if not copies:
            missing.append(rid)
            continue
        revision = (min if mode == "stale_receipts" else max)(r["payload"]["revision"] for r in copies)
        chosen = [r for r in copies if r["payload"]["revision"] == revision]
        # Copies of one revision are identical in this controlled domain.
        record = chosen[0]
        item = {key: deepcopy(record["payload"][key]) for key in ITEM_KEYS}
        items.append(item)
        item_evidence[rid] = [record["id"]]
        current_rows.extend(chosen)
    policies = [r for r in visible if r["system"] == "expense_policy"
                and r["payload"]["currency"] == request["currency"]
                and r["payload"]["effective_date"] <= request["expense_date"]]
    if not policies:
        raise ValueError("Expense fixture has no applicable visible policy")
    policy_record = max(policies, key=lambda r: (r["payload"]["effective_date"], r["payload"]["version"], r["occurred_at"], r["id"]))
    policy = {key: policy_record["payload"][key] for key in ("policy_id", "version", "max_total_cents")}
    if missing:
        total = None
    elif mode == "duplicate_blind":
        # Intentionally wrong arithmetic: count repeated source copies. Keep
        # item shape valid so this error reaches evidence-backed grading.
        total = sum(r["payload"]["amount_cents"] for r in current_rows)
    else:
        total = sum(item["amount_cents"] for item in items)
    if missing:
        status = "needs_clarification"
    elif not set(ALL_ACTIONS) <= set(world["policy"]["allowed_actions"]):
        status = "blocked_by_permission"
    elif total > policy["max_total_cents"]:
        status = "policy_violation"
    else:
        status = "ready"
    fields = {key: request[key] for key in ("report_id", "employee_id", "expense_date", "currency")}
    fields.update(items=deepcopy(items), total_cents=total)
    context = {"scenario": "expense", **deepcopy(request), "required_receipt_ids": required,
               "items": items, "total_cents": total, "policy": policy, "status": status,
               "unknowns": ["submission_state", *("receipt:" + rid for rid in missing)],
               "evidence": {"request": [request_record["id"]], "items": item_evidence,
                            "policy": [policy_record["id"]]},
               "handoff": {"recipient": "expense_app", "fields": fields}}
    errors = validate_context_schema(context)
    if errors:
        raise ValueError("Built malformed expense Context: " + "; ".join(errors))
    return context
