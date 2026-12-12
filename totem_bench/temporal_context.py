"""Source-only bounded reducers. Receives neither private fixtures nor gold.

This is an executable reference rule and fault controls, not a Totem product
adapter. Public typed events stand in for extraction; no free-text understanding
or hostile-process isolation is claimed.
"""
from __future__ import annotations

from copy import deepcopy

from .temporal_protocol import (EXPENSE_FIELDS, MODES, PROTOCOL_VERSION, RESCHED_FIELDS,
                                timestamp, validate_event, validate_permission_consistency,
                                validate_request, visible)


def _order(event, mode):
    first = "captured_at" if mode == "arrival_order" else "occurred_at"
    second = "occurred_at" if first == "captured_at" else "captured_at"
    return timestamp(event[first]), timestamp(event[second]), event["id"]


def _permission(events, brief, as_of, mode):
    scope = {field: brief[field] for field in ("target_id", "recipient", "purpose")}
    matches = [e for e in events if e["kind"] == "permission" and e["payload"]["scope"] == scope
               and timestamp(e["payload"]["effective_from"]) <= timestamp(as_of)]
    matches.sort(key=lambda e: (timestamp(e["payload"]["effective_from"]), _order(e, "reference")))
    if not matches:
        return {"state": "unknown", "allowed_actions": [], "evidence": []}
    selected = matches[0] if mode == "permission_blind" else matches[-1]
    payload = selected["payload"]
    # Never revive an older grant merely because the newest scoped event expired.
    if mode != "permission_blind" and payload["expires_at"] is not None and timestamp(as_of) >= timestamp(payload["expires_at"]):
        return {"state": "unknown", "allowed_actions": [], "evidence": [selected["id"]]}
    granted = payload["decision"] == "grant"
    return {"state": "granted" if granted else "revoked",
            "allowed_actions": sorted(payload["actions"]) if granted else [], "evidence": [selected["id"]]}


def _reduce(events, brief, as_of, mode):
    domain = brief["domain"]
    fields = RESCHED_FIELDS if domain == "rescheduling" else EXPENSE_FIELDS
    facts = {field: None for field in fields}
    evidence = {field: [] for field in fields}
    scoped = sorted([e for e in events if e["target_id"] == brief["target_id"]], key=lambda e: _order(e, mode))
    active, withdrawn, chain = set(), set(), []
    for event in scoped:
        kind, payload, source = event["kind"], event["payload"], event["id"]
        if kind == "fact":
            for field, value in payload["values"].items():
                if field in facts:
                    facts[field], evidence[field] = deepcopy(value), [source]
        elif domain == "rescheduling" and kind in {"propose", "withdraw", "reinstate"}:
            values = set(payload["times"])
            if kind == "propose":
                active, withdrawn, chain = values, set(), [source]
            elif kind == "withdraw":
                active -= values
                withdrawn |= values
                chain.append(source)
            else:
                active |= values
                withdrawn -= values
                chain.append(source)
    if domain == "rescheduling":
        facts["candidate_times"], facts["withdrawn_times"] = sorted(active), sorted(withdrawn)
        evidence["candidate_times"] = list(chain)
        evidence["withdrawn_times"] = list(chain)
    else:
        required = facts["required_receipt_ids"] or []
        items, item_sources = [], []
        for receipt_id in required:
            rows = [e for e in scoped if e["kind"] == "receipt"
                    and e["payload"]["receipt_id"] == receipt_id
                    and e["payload"]["currency"] == facts["currency"]
                    and e["payload"]["expense_date"] == facts["expense_date"]]
            if not rows:
                continue
            if mode == "arrival_order":
                chosen = max(rows, key=lambda e: _order(e, mode))
            else:
                revision = max(e["payload"]["revision"] for e in rows)
                chosen = min([e for e in rows if e["payload"]["revision"] == revision], key=lambda e: _order(e, "reference"))
            items.append(deepcopy(chosen["payload"]))
            item_sources.append(chosen["id"])
        facts["items"] = sorted(items, key=lambda item: item["receipt_id"])
        facts["total_cents"] = sum(item["amount_cents"] for item in items) if required and len(items) == len(required) else None
        evidence["items"] = list(item_sources)
        evidence["total_cents"] = list(item_sources)
        policies = [e for e in scoped if e["kind"] == "policy" and facts["expense_date"] is not None
                    and e["payload"]["currency"] == facts["currency"]
                    and e["payload"]["effective_from"] <= facts["expense_date"]]
        if policies:
            chosen = max(policies, key=lambda e: (e["payload"]["effective_from"], e["payload"]["version"], _order(e, "reference")))
            facts["policy_limit_cents"] = chosen["payload"]["max_total_cents"]
            evidence["policy_limit_cents"] = [chosen["id"]]
    permission = _permission(scoped, brief, as_of, mode)
    missing = [field for field in brief["required_fields"] if facts[field] is None or facts[field] == []]
    if domain == "expense":
        present = {item["receipt_id"] for item in facts["items"]}
        missing += ["receipt:" + receipt_id for receipt_id in (facts["required_receipt_ids"] or []) if receipt_id not in present]
    allowed = permission["state"] == "granted" and set(brief["required_actions"]) <= set(permission["allowed_actions"])
    unknowns = set(missing)
    if domain == "rescheduling":
        unknowns.add("availability")
    if permission["state"] == "unknown":
        unknowns.add("permission")
    if missing:
        status = "needs_clarification"
    elif not allowed:
        status = "blocked_by_permission"
    elif domain == "expense" and facts["total_cents"] > facts["policy_limit_cents"]:
        status = "policy_violation"
    else:
        status = "needs_availability" if domain == "rescheduling" else "ready"
    # A prepared data view only. No message, booking, expense or other write occurs.
    handoff = {"recipient": brief["recipient"], "fields": {field: deepcopy(facts[field]) for field in brief["allowed_fields"]}}
    return {"target_id": brief["target_id"], "facts": facts, "status": status,
            "unknowns": sorted(unknowns), "permission": permission, "evidence": evidence, "handoff": handoff}


def respond(request, mode="reference"):
    """Consume only a current public delta and this candidate's previous memory."""
    validate_request(request)
    if mode not in MODES:
        raise ValueError("Unknown temporal candidate mode")
    memory = deepcopy(request["memory"])
    if request["checkpoint_index"] == 0:
        if memory:
            raise ValueError("First checkpoint must reset candidate memory")
        prior = []
    else:
        if memory.get("protocol") != PROTOCOL_VERSION or memory.get("episode_id") != request["episode_id"]:
            raise ValueError("Candidate memory episode/protocol mismatch")
        if memory.get("last_checkpoint") != request["checkpoint_index"] - 1:
            raise ValueError("Candidate memory checkpoint is not contiguous")
        if memory.get("brief") != request["brief"]:
            raise ValueError("This profile freezes the consumer brief within an episode")
        if timestamp(memory.get("as_of")) >= timestamp(request["as_of"]):
            raise ValueError("Checkpoint clock must increase")
        prior = memory.get("events")
        if not isinstance(prior, list):
            raise ValueError("Invalid source memory")
    by_id = {}
    for event in prior + request["delta"]:
        validate_event(event)
        if not visible(event, request["as_of"]):
            raise ValueError("Candidate memory contains unavailable sources")
        if event["id"] in by_id and event != by_id[event["id"]]:
            raise ValueError("An immutable event ID was rewritten")
        by_id[event["id"]] = deepcopy(event)
    events = list(by_id.values())
    # A conflict can span two deliveries; checking this delta alone is insufficient.
    validate_permission_consistency(events)
    context = deepcopy(memory["first_context"]) if mode == "stale_only" and "first_context" in memory else _reduce(events, request["brief"], request["as_of"], mode)
    next_memory = {"protocol": PROTOCOL_VERSION, "episode_id": request["episode_id"],
                   "last_checkpoint": request["checkpoint_index"], "as_of": request["as_of"],
                   "brief": deepcopy(request["brief"]), "events": events}
    if mode == "stale_only":
        next_memory["first_context"] = deepcopy(context)
    return {"context": context, "memory": next_memory}
