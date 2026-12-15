"""Optional first-wheel objective followed by native independent validation.

Offline experiment only. It cannot issue an outbound permit or alter the live
merchant route. Source availability is derived from the synthetic host task,
not from whatever the candidate decides to return.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .context_flow import Provider, run
from .context_profiles import PROFILES
from .context_provider import provide
from .context_types import Paper, Preview, Task
from .exam import freeze as validate
from .portfolio33 import Prior, component_direct
from .portfolio33 import freeze as propose
from .r3_contract import snapshot
from .task_trigger import _state
from .wire import digest

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Locked:
    token: str
    examiner: str | None
    status: str
    reason: str


def _prepare(
    task: Task, prior: Prior, allowed: list[str], limit: int | None
) -> tuple[Locked, Task, Row, Row]:
    t = Task.model_validate(task.model_dump())
    p = Prior.model_validate(prior.model_dump())
    goal = t.requirements
    if t.proposals or t.brief or t.previous_brief or not goal or t.count != 1:
        raise ValueError("single structured task required")
    if t.scene != p.scene or any(
        set(getattr(goal, k)) != set(getattr(p, k))
        for k in ("required", "optional", "forbidden")
    ):
        raise ValueError("scope mismatch")
    if (
        len(set(allowed)) != len(allowed)
        or set(allowed) - PROFILES[t.scene].labels.keys()
    ):
        raise ValueError("invalid synthetic policy")
    scope = set(allowed) & set(goal.required + goal.optional)
    src = _state(t, t.at)[0]
    now = sorted(k for k in scope if k in src and src[k].status == "known")
    if sorted(p.available) != now:
        raise ValueError("prior is stale or not scoped")
    config = dict(
        scene=t.scene, purpose=t.purpose, version="simulation.33", allowed=now
    )
    if limit is None:
        # None designates exact factorization, not an unlimited sampling loop.
        optimum = component_direct(p)
        good = optimum["score"] is not None
        record = dict(
            scene=t.scene,
            version="component-exact/3.3",
            prior=p.model_dump(),
            status="selected" if good else "abstain",
            selected=optimum if good else None,
            rated=optimum["rated"],
            limit=None,
            alternatives=[],
            reason="exact_components" if good else "infeasible",
            dispatch_allowed=False,
        )
        decision = dict(record, ticket_id=digest(record))
    else:
        decision = propose(p, limit=limit).inspect()
    selection = decision["selected"]
    key = [snapshot(t), sorted(allowed), decision["ticket_id"]]
    if not selection:
        return (
            Locked(digest(key), None, "abstain", decision["reason"]),
            t,
            decision,
            config,
        )
    proposal = Paper(
        id="objective-" + decision["ticket_id"],
        fields=selection["required"],
        bonus=selection["optional"],
    )
    t.proposals = [proposal]
    exam = validate(t, policy=config)
    r = exam.inspect()
    if r["status"] == "waiting":
        for keyname in ("required", "optional"):
            if set(r["plan"][keyname]) != set(selection[keyname]):
                raise ValueError("validated scope drift")
    return (
        Locked(digest([*key, exam.exam_id]), exam.exam_id, r["status"], r["reason"]),
        t,
        decision,
        config,
    )


def seal(
    task: Task, prior: Prior, *, allowed: list[str], limit: int | None = None
) -> Locked:
    """The assessor does not accept candidate data or student callbacks."""
    return _prepare(task, prior, allowed, limit)[0]


def review(
    x: Preview,
    prior: Prior,
    *,
    allowed: list[str],
    limit: int | None,
    expected: Locked,
    provider: Provider = provide,
) -> Row:
    local = Preview.model_validate(x.model_dump())
    if local.candidates or local.expected_plan_id is not None:
        raise ValueError("external batch or label not accepted")
    lock, t, choice, config = _prepare(local.task, prior, allowed, limit)
    meta: Row = dict(
        mode="synthetic_only",
        dispatch_allowed=False,
        projection={},
        proofs={},
        supply_count=0,
        eligible=0,
    )
    if lock != expected:
        return dict(meta, status="blocked", reason="changed_before_supply")
    meta.update(token=lock.token, choice=choice, exam=lock.examiner)
    if lock.status != "waiting":
        return dict(meta, status=lock.status, reason=lock.reason)
    paper = validate(t, policy=config)
    if paper.exam_id != lock.examiner:
        raise ValueError("seal does not match")
    local.task = t
    result = run(local, expected_exam=paper, policy=config, provider=provider)
    log = result.internal
    packages = log.get("packages", [])
    meta.update(
        question=paper.rubric()["question"],
        supply_count=len(packages),
        eligible=sum(bool(p["eligible"]) for p in packages),
    )
    if result.permit is None:
        return dict(meta, status=log["status"], reason=log["reason"])
    chosen = choice["selected"]
    fields = set(result.permit.projection)
    must = set(chosen["required"])
    if not must <= fields <= must.union(chosen["optional"]):
        raise ValueError("unjustified projection")
    meta.update(
        projection=dict(result.permit.projection),
        proofs={k: result.permit.packet.fields[k].evidence for k in sorted(fields)},
        package_score=next(p["score"] for p in packages if p["selected"]),
    )
    return dict(meta, status="shadow", reason="verified_preview")
