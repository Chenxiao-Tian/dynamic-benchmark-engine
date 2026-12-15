"""Final whole-packet verification and a separate post-projection check."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .context import _gate, _scenario, _snapshot
from .context_fence import enforce
from .context_profiles import PROFILES
from .context_types import Preview, Task
from .d32_evidence import cites_mixed, mixed_evidence, scoped_prefix
from .models import Observation
from .r3_contract import Permit
from .store import Conflict
from .task_coordinator import changes_due

if TYPE_CHECKING:
    from .context_store import ContextStore


def verify_projection(
    permit: Permit, at: str, updates: list[Observation]
) -> dict[str, str]:
    permit = Permit.model_validate(permit.model_dump())
    task = permit.task
    packet = permit.packet
    window = Preview(task=task, recheck_at=at, updates=updates, candidates=[packet])
    current_task = Task.model_validate(
        dict(
            task.model_dump(),
            observations=[o.model_dump() for o in task.observations + updates],
        )
    )
    current_task = scoped_prefix(current_task, window.recheck_at)
    scenario = _scenario(current_task)
    plan = permit.plan
    if (
        plan.get("status") != "waiting"
        or not isinstance(plan.get("reference"), dict)
        or not all(
            isinstance(plan.get(name), list)
            and all(isinstance(k, str) for k in plan[name])
            and len(set(plan[name])) == len(plan[name])
            for name in ("required", "optional", "forbidden", "selected")
        )
    ):
        raise Conflict("malformed_plan")
    hard, bonus = set(plan["required"]), set(plan["optional"])
    allowed = set(permit.allowed)
    keys = set(packet.fields)
    universe = set(PROFILES[task.scene].labels)
    if (
        not hard
        or not hard <= keys
        or hard != set(plan["selected"])
        or hard != set(plan["reference"])
        or len(allowed) != len(permit.allowed)
        or not (keys | bonus) <= allowed <= universe
        or set(plan["forbidden"]) != universe - allowed
        or hard & bonus
    ):
        raise Conflict("policy_denied")

    # A closing snapshot can conceal an intervening change and restoration.
    # Every visibility / effective-time boundary is atomic. Include omitted
    # bonus items because their evidence was part of the frozen rubric.
    audience = "/".join((task.principal, task.recipient, task.purpose))
    ticks = changes_due(
        current_task.observations, task.entity, audience, task.at, window.recheck_at
    )
    frozen = _snapshot(scenario, task.at)
    if _gate(packet, scenario, frozen, plan) or cites_mixed(
        packet, mixed_evidence(task, allowed)
    ):
        raise Conflict("recheck_failed")
    if any(frozen["fields"][k] != plan["reference"][k] for k in hard):
        raise Conflict("stale_reference")
    latest = frozen
    for tick in sorted({t for t, _ in ticks} | {window.recheck_at}):
        if tick == task.at:
            continue
        latest = _snapshot(scenario, tick)
        if latest["review"] or any(
            latest["fields"][k] != frozen["fields"][k] for k in keys | bonus
        ):
            raise Conflict("stale_reference")
    if _gate(packet, scenario, latest, plan):
        raise Conflict("recheck_failed")
    # Compare projection computed by D2 to a second reconstruction using current facts.
    approved = hard | (bonus & keys)
    fields = {k: latest["fields"][k]["value"] for k in sorted(approved)}
    if (
        fields != permit.projection
        or approved.intersection(plan["forbidden"])
        or any(packet.fields[k].value != fields[k] for k in approved)
    ):
        raise Conflict("projection_mismatch")
    return fields


def verify_current(
    db: ContextStore, permit: Permit, at: str, updates: list[Observation]
) -> dict[str, str]:
    b = permit.binding
    if not enforce(db, b, permit.task, at, updates, decision_id=permit.decision_id):
        raise Conflict("permission history incomplete or revoked")
    current = db.current(b.task_id)
    if (
        not current
        or current["status"] != "ready"
        or any(current.get(k) != v for k, v in b.model_dump().items())
        or current["decision_id"] != permit.decision_id
        or current["plan_id"] != permit.plan.get("plan_id")
    ):
        raise Conflict("stale_revision")
    policy = db.active_policy(b.scene)
    try:
        if (
            policy
            and (
                policy["version"] != b.policy_version
                or not set(permit.allowed) <= set(policy["config"]["allowed"])
            )
        ) or (not policy and b.policy_version != "default"):
            raise Conflict("policy_changed")
        return verify_projection(permit, at, updates)
    except (Conflict, ValueError):
        db.invalidate(b, "recheck_failed")
        raise
