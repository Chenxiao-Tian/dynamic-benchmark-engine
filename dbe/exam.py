"""R3.2 first wheel. Only the task and policy are visible here.

The canonical record belongs to the examiner. Its hash checks reproducibility,
not authorization. A later run reconstructs it before invoking any supplier.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from .check_budget import CheckBudget
from .context_profiles import PROFILES
from .context_types import Task
from .goal_interpreter import interpret
from .paper_builder import propose
from .paper_review import review
from .r3_contract import snapshot
from .requirement_review import inspect_goal
from .store import Conflict
from .task_trigger import _state, decide
from .wire import digest

Row = dict[str, Any]


@dataclass(frozen=True, slots=True)
class FrozenExam:
    _record: bytes = field(repr=False)

    @property
    def exam_id(self) -> str:
        return sha256(self._record).hexdigest()

    def inspect(self) -> Row:
        """Internal reviewer only. Each read returns an independent copy."""
        return dict(json.loads(self._record))

    def rubric(self) -> Row:
        """Criteria for a reviewer, without answer values or source documents."""
        r = self.inspect()
        return dict(
            exam_id=self.exam_id,
            status=r["status"],
            reason=r["reason"],
            action=r["trigger"]["action"],
            at=r["at"],
            scene=r["scene"],
            **r["rubric"],
        )


def _prior(task: Task) -> Task | None:
    if not task.previous_at:
        return None
    confirmed = task.previous_requirements
    text = task.previous_brief
    if text is None and confirmed is None and task.signal != "goal":
        text = task.brief
        confirmed = task.requirements
        if confirmed and confirmed.confirmed_at > task.previous_at:
            # The new confirmation is information we did not yet have at the watermark.
            confirmed = None
    return Task.model_validate(
        dict(
            task.model_dump(),
            signal="task_start",
            previous_at=None,
            previous_brief=None,
            previous_requirements=None,
            brief=text or "",
            requirements=confirmed.model_dump() if confirmed else None,
            at=task.previous_at,
            proposals=None,
            observations=[
                o.model_dump()
                for o in task.observations
                if o.available_at <= task.previous_at
            ],
        )
    )


def _readers(task: Task) -> Row:
    clean = task.model_copy(update={"proposals": None}, deep=True)
    # Neither parser sees the other interpretation. Commit both before comparing.
    independent = inspect_goal(clean.model_copy(deep=True))
    audit_id = digest(independent.model_dump())
    goal = interpret(clean.model_copy(deep=True))
    previous = _prior(clean)
    trigger = decide(
        clean,
        goal,
        independent,
        interpret(previous) if previous else None,
        inspect_goal(previous) if previous else None,
    )
    return dict(goal=goal, audit=independent, audit_id=audit_id, trigger=trigger)


def _policy(task: Task, policy: Row | None) -> Row:
    profile = PROFILES[task.scene]
    if policy is None:
        policy = dict(
            scene=task.scene,
            version="default",
            purpose=profile.purpose,
            allowed=list(profile.labels),
        )
    if (
        policy.get("scene") != task.scene
        or policy.get("purpose") != task.purpose
        or not isinstance(policy.get("version"), str)
        or not policy["version"]
        or not isinstance(policy.get("allowed"), list)
        or not all(isinstance(k, str) for k in policy["allowed"])
        or len(set(policy["allowed"])) != len(policy["allowed"])
        or set(policy["allowed"]) - profile.labels.keys()
    ):
        raise Conflict("policy_denied")
    return dict(
        scene=task.scene,
        version=policy["version"],
        purpose=task.purpose,
        allowed=sorted(policy["allowed"]),
    )


def _assemble(
    task: Task,
    policy: Row,
    data: Row,
    stage: Callable[[str, str], None],
    budget: CheckBudget | None = None,
) -> FrozenExam:
    if budget is not None:
        budget = CheckBudget.model_validate(budget.model_dump())
        budget.validate_scene(task)
    goal, audit, trigger = data["goal"], data["audit"], data["trigger"]
    record: Row = dict(
        version="exam/3.2",
        at=task.at,
        scene=task.scene,
        snapshot=snapshot(task),
        policy=policy,
        trigger=trigger,
        diagnostics={},
        rubric={},
        questions=[],
        plan=None,
        budget=task.count,
        experiment=budget.model_dump() if budget is not None else None,
        proposal_digest=digest([p.model_dump() for p in task.proposals or []]),
        reader_digests=[digest(goal.model_dump()), data["audit_id"]],
    )

    def finish(status: str, reason: str) -> FrozenExam:
        record.update(status=status, reason=reason)
        return FrozenExam(
            json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        )

    action = trigger["action"]
    if action == "stop":
        return finish("abstain", "no_evidence")
    if action == "skip":
        return finish("unchanged", "unchanged")
    if action == "clarify":
        return finish("clarify", "goal_ambiguous")
    # A proposal cannot resolve disagreement between two independent readers.
    if set(goal.required) != set(audit.required):
        return finish("clarify", "goal_ambiguous")
    denied = {k for k, v in _state(task, task.at)[0].items() if v.status == "withheld"}
    permitted = (
        set(policy["allowed"]) - set(goal.forbidden) - set(audit.forbidden) - denied
    )
    record["permitted"] = sorted(permitted)
    if not set(goal.required + audit.required) <= permitted:
        return finish("abstain", "policy_denied")
    goal = goal.model_copy(deep=True)
    goal.optional = [k for k in goal.optional if k in permitted]
    drafts = propose(task.model_copy(deep=True), goal)
    if budget is not None:
        drafts = budget.seed(task, drafts)
    stage("C1", "ok" if drafts else "abstain")
    log = record["diagnostics"]
    log.update(
        activity=goal.activity, reader_digest=data["audit_id"], proposed=len(drafts)
    )
    record["questions"] = [q.model_dump() for q in drafts]
    if not drafts:
        return finish("abstain", "no_eligible_paper")
    plan = review(task.model_copy(deep=True), audit, drafts, budget=budget)
    record["plan"] = plan
    log.update(
        plan_id=plan.get("plan_id", ""),
        required=plan.get("required", []),
        optional=plan.get("optional", []),
        papers=plan.get("papers", []),
        review_reason=plan.get("reason", ""),
        comparison=plan["stats"]["comparison"],
    )
    stage("C2", plan["status"])
    if plan["status"] != "waiting":
        return finish(
            plan["status"],
            "goal_ambiguous" if plan["status"] == "clarify" else "no_eligible_paper",
        )
    if not set(plan["required"] + plan["optional"]) <= permitted:
        return finish("blocked", "policy_denied")
    labels = PROFILES[task.scene].labels
    eligible = [r for r in plan["papers"] if r["eligible"]]
    record["rubric"] = dict(
        question=plan["question"],
        items=[
            dict(
                field=k,
                label=labels[k],
                kind=kind,
                metric="current_value_and_admissible_evidence",
                points=10 if kind == "required" else 2,
                missing="veto" if kind == "required" else "no_bonus",
            )
            for kind in ("required", "optional")
            for k in plan[kind]
        ],
        guards=[
            "scope",
            "authorization",
            "validity",
            "all_claims",
            "pre_delivery_recheck",
        ],
        generated=len(drafts),
        eligible=len(eligible),
        margin=plan["stats"]["comparison"].get("margin"),
    )
    return finish("waiting", "paper_frozen")


def freeze(
    task: Task, *, policy: Row | None = None, budget: CheckBudget | None = None
) -> FrozenExam:
    """Side-effect free planning. No provider, candidate batch or user outcome."""
    task = Task.model_validate(task.model_dump())
    return _assemble(
        task, _policy(task, policy), _readers(task), lambda key, status: None, budget
    )
