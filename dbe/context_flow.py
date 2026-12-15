"""R3.2 orchestrator. Only trusted fixture inputs reach this private pilot."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Any
from uuid import uuid4

from .check_budget import CheckBudget
from .context_delivery import verify_projection
from .context_demo import fixture
from .context_fence import enforce
from .context_profiles import PROFILES
from .context_provider import Batch as SupplyBatch
from .context_provider import _decode, provide
from .context_store import ContextStore
from .context_types import Candidate, Demo, Preview, Task
from .exam import FrozenExam, _assemble, _policy, _readers
from .package_review import select_package
from .r3_contract import Batch, Binding, Permit, ProviderRequest, snapshot, visible
from .store import Conflict
from .task_coordinator import changes_due
from .task_trigger import _state
from .wire import digest

Row = dict[str, Any]
Provider = Callable[[ProviderRequest], list[Candidate] | Batch | SupplyBatch]


@dataclass
class Outcome:
    internal: Row
    permit: Permit | None = None


def bind(tenant: str, task_id: str, revision: int, task: Task, version: str) -> Binding:
    grants = [
        o.model_dump()
        for o in visible(task)
        if o.kind == "permission" and o.available_at <= task.at
    ]
    return Binding(
        tenant_id=tenant,
        task_id=task_id,
        revision=revision,
        scene=task.scene,
        principal=task.principal,
        recipient=task.recipient,
        entity=task.entity,
        purpose=task.purpose,
        policy_version=version,
        grant_version=digest(grants),
        snapshot_id=snapshot(task),
        trace_id=uuid4().hex,
    )


def run(
    x: Preview,
    *,
    tenant: str = "demo",
    task_id: str = "simulation",
    event_id: str | None = None,
    storage: ContextStore | None = None,
    policy: Row | None = None,
    provider: Provider = provide,
    expected_exam: FrozenExam | None = None,
    budget: CheckBudget | None = None,
) -> Outcome:
    """One call may create a ready permit. It never contacts a recipient."""
    start = perf_counter()
    x = Preview.model_validate(x.model_dump())
    task = x.task
    profile = PROFILES[task.scene]
    old = None
    if storage is not None:
        if budget is not None:
            raise ValueError("verification cost trial is offline only")
        if policy is not None or tenant != storage.tenant_id or not event_id:
            raise ValueError("scope or event mismatch")
        current = storage.active_policy(task.scene)
        if current:
            policy = dict(
                scene=task.scene, version=current["version"], **current["config"]
            )
        old = storage.current(task_id)
    policy = _policy(task, policy)
    if old and any(
        old[k] != getattr(task, k)
        for k in ("scene", "principal", "entity", "recipient", "purpose")
    ):
        raise Conflict("task binding changed")
    data = _readers(task)
    trigger = data["trigger"]
    rev = old["revision"] if old else 0
    b = bind(tenant, task_id, rev + 1, task, policy["version"])
    log: Row = dict(
        trace_id=b.trace_id,
        revision=b.revision,
        policy_version=b.policy_version,
        scene=task.scene,
        trigger=trigger,
        stages=[],
        decision_id=None,
        preview={},
    )

    def stage(key: str, status: str, reason: str = "") -> None:
        elapsed = round((perf_counter() - start) * 1000)
        log["stages"].append(
            dict(stage=key, status=status, reason=reason, elapsed_ms=elapsed)
        )
        if storage:
            storage.event(b, key, status, reason, elapsed, task.at)

    def finish(status: str, reason: str, permit: Permit | None = None) -> Outcome:
        identity = (
            permit.decision_id if permit else digest([b.model_dump(), status, reason])
        )
        log.update(
            status=status,
            reason=reason,
            decision_id=identity,
            elapsed_ms=round((perf_counter() - start) * 1000),
        )
        if storage:
            storage.decide(b, status, reason, log.get("plan_id", ""), identity)
        return Outcome(log, permit)

    # Even an idempotent retry can carry a later withdrawal.
    complete = not storage or enforce(storage, b, task, x.recheck_at, x.updates)
    if complete and trigger["action"] == "skip" and not x.updates:
        # Never accept a no-op for another identity, superseded policy or older clock.
        if old and (task.at < old["at"] or old["policy_version"] != b.policy_version):
            raise Conflict("stale no-op")
        # No revision, no delivery, keep existing work intact.
        log.update(
            revision=rev,
            status="unchanged",
            reason="unchanged",
            elapsed_ms=round((perf_counter() - start) * 1000),
        )
        log["stages"].append(dict(stage="B", status="skip", reason="unchanged"))
        return Outcome(log)
    if storage and not storage.advance(b, rev, event_id or "", task.at):
        # An already handled input must not swallow a later authoritative fact.
        # Conservative invalidation is needed even for unscored claims in the original packet.
        if (
            complete
            and old
            and old["snapshot_id"] == b.snapshot_id
            and old["status"] == "ready"
        ):
            amended = task.model_copy(
                update={"observations": task.observations + x.updates}
            )
            # A retry can carry a temporary correction that has already expired.
            # Compare every effective change, including known timer boundaries.
            original = _state(task, task.at)
            audience = "/".join((task.principal, task.recipient, task.purpose))
            ticks = changes_due(
                amended.observations, task.entity, audience, task.at, x.recheck_at
            )
            if any(
                original != _state(amended, tick)
                for tick in sorted({t for t, _ in ticks} | {x.recheck_at})
            ):
                storage.invalidate(
                    Binding.model_validate({k: old[k] for k in Binding.model_fields}),
                    "reference_changed",
                )
                log.update(
                    revision=rev,
                    status="blocked",
                    reason="reference_changed",
                    elapsed_ms=round((perf_counter() - start) * 1000),
                )
                return Outcome(log)
        log.update(
            revision=rev,
            status="unchanged" if complete else "blocked",
            reason="same_event" if complete else "revoked",
            elapsed_ms=round((perf_counter() - start) * 1000),
        )
        return Outcome(log)
    stage("B", trigger["action"], trigger["reason"])
    if not complete or (storage and not enforce(storage, b, task, task.at, [])):
        return finish("blocked", "revoked")
    if trigger["action"] == "skip":
        return finish("blocked", "recheck_failed")
    exam = _assemble(task, policy, data, stage, budget)
    record = exam.inspect()
    log.update(record["diagnostics"], exam_id=exam.exam_id)
    if record["status"] != "waiting":
        return finish(record["status"], record["reason"])
    if expected_exam is not None and expected_exam != exam:
        return finish("blocked", "stale_revision")
    plan = record["plan"]
    permitted = set(record["permitted"])
    if x.expected_plan_id is not None and x.expected_plan_id != plan["plan_id"]:
        return finish("blocked", "stale_revision")
    if not set(plan["required"] + plan["optional"]) <= permitted:
        return finish("blocked", "policy_denied")
    # Provider sees a source projection only. Do not pass a brief, plan, answers or judgments.
    source = []
    try:
        for o in visible(task):
            _, keys = _decode(o.text)
            if (
                keys
                and keys.keys() <= permitted
                and o.valid_from <= task.at
                and (not o.valid_to or o.valid_to > task.at)
            ):
                source.append(
                    o.model_copy(
                        update={
                            "access": [
                                "/".join((task.principal, task.recipient, task.purpose))
                            ]
                        },
                        deep=True,
                    )
                )
    except ValueError:
        return finish("blocked", "invalid_batch")
    req = ProviderRequest(
        binding=b.model_copy(deep=True),
        at=task.at,
        allowed=sorted(permitted),
        observations=source,
    )
    try:
        sent = req.model_copy(deep=True)
        reply = provider(sent)
        if sent != req:
            raise ValueError("provider mutated request")
        if isinstance(reply, SupplyBatch):
            if reply.status not in {
                "ok",
                "partial",
                "no_facts",
                "denied",
                "timeout",
                "invalid_source",
                "unavailable",
                "construction_failed",
            }:
                raise ValueError("invalid supplier status")
            if (
                not isinstance(reply.missing, dict)
                or reply.missing.keys()
                - {
                    "denied",
                    "expired",
                    "absent",
                    "conflict",
                    "withdrawn",
                    "unconfirmed",
                    "mixed_scope",
                }
                or any(type(v) is not int or v < 0 for v in reply.missing.values())
                or sum(reply.missing.values()) > len(req.allowed)
                or type(reply.elapsed_ns) is not int
                or reply.elapsed_ns < 0
                or (reply.status == "no_facts" and reply.candidates)
                or (reply.status in {"ok", "partial"} and not reply.candidates)
            ):
                raise ValueError("invalid supplier metrics")
            if reply.status not in {"ok", "partial", "no_facts"}:
                reason = "timeout" if reply.status == "timeout" else "invalid_batch"
                stage("D1", "error", reason)
                return finish("blocked", reason)
            batch = Batch.model_validate(
                dict(
                    binding=reply.binding.model_dump(),
                    candidates=[c.model_dump() for c in reply.candidates],
                )
            )
            log["supply"] = dict(
                status=reply.status,
                missing=dict(reply.missing),
                elapsed_ns=reply.elapsed_ns,
                count=len(batch.candidates),
                pool_id=digest(
                    [
                        b.model_dump(exclude={"trace_id"}),
                        [c.id for c in batch.candidates],
                    ]
                ),
            )
        elif isinstance(reply, Batch):
            batch = Batch.model_validate(reply.model_dump())
        elif isinstance(reply, list) and not reply:
            batch = Batch(binding=req.binding, candidates=[])
        else:
            raise ValueError("unbound provider response")
        if len(batch.candidates) > req.limit:
            raise ValueError("pool over budget")
    except TimeoutError:
        stage("D1", "error", "timeout")
        return finish("blocked", "timeout")
    except (ValueError, OSError, TypeError, AttributeError, RecursionError):
        stage("D1", "error")
        return finish("blocked", "invalid_batch")
    if req.binding != b or batch.binding != b:
        return finish("blocked", "stale_revision")
    stage("D1", "ok" if batch.candidates else "abstain")
    restricted = {
        k: plan[k]
        for k in (
            "plan_id",
            "status",
            "selected",
            "required",
            "optional",
            "reference",
            "forbidden",
        )
    }
    restricted["forbidden"] = sorted(set(profile.labels) - permitted)
    ranking = select_package(task, restricted, batch.candidates)
    log.update(packages=ranking["packages"], winner=ranking["winner"])
    stage("D2", ranking["status"], ranking["reason"])
    if ranking["status"] != "ready":
        return finish(ranking["status"], ranking["reason"])
    packet = next(c for c in batch.candidates if c.id == ranking["winner"])
    permit = Permit(
        binding=b,
        task=task,
        allowed=sorted(permitted),
        packet=packet,
        plan=restricted,
        projection=ranking["projection"],
    )
    try:
        projection = verify_projection(permit, x.recheck_at, x.updates)
    except (Conflict, ValueError):
        stage("E", "blocked", "recheck_failed")
        return finish("blocked", "recheck_failed")
    log.update(
        preview=projection,
        reference=plan["reference"],
        questions=record["questions"],
        source_at=task.at,
    )
    stage("E", "preview")
    return finish("ready", "selected", permit)


def simulate(tenant: str, demo: Demo, policy: Row) -> Row:
    result = run(
        fixture(demo.model_copy(update={"count": 1})), tenant=tenant, policy=policy
    ).internal
    # Synthetic fixture expectations only. They are consulted after all decisions.
    keys = {
        "fitness": ("minutes place equipment", "place noise partner"),
        "ride": ("pickup destination arrive", "car baggage riders"),
        "meeting": ("room start topic", "organizer format agenda"),
        "shopping": ("size budget item", "returns deadline width"),
        "breakfast": ("address milk deadline", "budget flavor contact"),
    }
    must = set(keys[demo.scene][int(demo.variant == "switch")].split())
    return dict(
        status=result["status"],
        missing=result["status"] == "ready" and not must <= result["preview"].keys(),
    )
