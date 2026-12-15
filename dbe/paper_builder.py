"""R3 local examiner drafts. A budget is an upper bound, never a quota.

A paper's controlled prompt covers hard tests. Its bonus list changes the
preference checks run by the reviewer. Only those changes create alternatives.
"""

from itertools import combinations, islice
from typing import Any

from .context_profiles import PROFILES
from .context_types import Paper, Task
from .goal_interpreter import RULES, support, unmatched_preferences
from .question_alignment import render_context_question
from .r3_contract import VERSION, Goal
from .wire import digest

TEMPLATE_VERSION = VERSION + ".C1.2"


def _available(task: Task, goal: Goal) -> list[str]:
    if not goal.optional:
        return []
    facts = support(task, goal.optional)
    unmet = unmatched_preferences(task, goal, facts)
    return [
        key
        for key in PROFILES[task.scene].labels
        if key in facts and key not in unmet and facts[key]["status"] == "known"
    ]


def _invalid(task: Task, goal: Goal) -> str | None:
    if goal.unclear or not goal.required:
        return "clarify"
    if set(goal.required + goal.optional + goal.forbidden) - set(
        PROFILES[task.scene].labels
    ):
        return "unknown_field"
    return None


def propose(task: Task, goal: Goal) -> list[Paper]:
    """Do not repair, augment or otherwise influence external submissions."""
    if task.proposals is not None:
        return [q.model_copy(deep=True) for q in task.proposals]
    if _invalid(task, goal):
        return []
    required = [k for k in PROFILES[task.scene].labels if k in goal.required]
    bonus = _available(task, goal)
    prompt = render_context_question(
        dict(
            family=task.scene,
            recipient=task.recipient,
            purpose=task.purpose,
            fields=required,
        )
    )
    alternatives = (
        list(keys) for n in range(len(bonus), -1, -1) for keys in combinations(bonus, n)
    )
    return [
        Paper(
            id="draft-"
            + digest([TEMPLATE_VERSION, task.scene, goal.activity, required, keys])[
                :20
            ],
            fields=required,
            bonus=keys,
            question=prompt,
        )
        for keys in islice(alternatives, task.count)
    ]


def describe(task: Task, goal: Goal, papers: list[Paper]) -> dict[str, Any]:
    """Internal, value-free diagnostics. Never award scores or select a paper."""
    keys = goal.required + goal.optional
    facts = support(task, keys)
    missing = [k for k in keys if facts[k]["status"] != "known"]
    unmet = unmatched_preferences(task, goal, facts)
    signatures = {(frozenset(p.fields), frozenset(p.bonus)) for p in papers}
    uncovered = [k for k in goal.required if not any(k in q.fields for q in papers)]
    failure = _invalid(task, goal) or ("empty" if not papers else None)
    external = task.proposals is not None
    eligible = [k for k in goal.optional if k not in missing and k not in unmet]
    # The optional subset is the only degree of freedom in natural drafts.
    # Distinguish an exhausted, valid search space from a budget truncation.
    possible = (
        len(signatures)
        if external
        else 0
        if _invalid(task, goal)
        else 2 ** len(eligible)
    )
    return dict(
        template=f"{TEMPLATE_VERSION}.{task.scene}",
        goal_rules=RULES,
        kind="external" if external else "current_value_and_evidence",
        activity=goal.activity,
        at=task.at,
        basis="native_reference_at_task_time",
        weight_source="submitted-papers/1",
        failure=failure,
        clarify=list(goal.unclear),
        missing_evidence=missing,
        unmatched_preferences=unmet,
        eligible_preferences=eligible,
        uncovered=uncovered,
        budget=task.count,
        hard_variants=len({frozenset(q.fields) for q in papers}),
        distinct_possible=possible,
        truncated=not external and possible > task.count,
        untested_combinations=max(0, possible - len(signatures)),
        generated=len(papers),
        complete_hard_scope=sum(set(q.fields) == set(goal.required) for q in papers),
        duplicate_count=len(papers) - len(signatures),
        rules=[
            dict(
                key=k,
                label=PROFILES[task.scene].labels.get(k),
                required=k in goal.required,
                metric="exact_value_and_admissible_proof",
                weight=10 if k in goal.required else 2 if k in eligible else 0,
                missing="reject" if k in goal.required else "omit_bonus",
                proof_options=facts[k]["proofs"] if k not in missing else [],
            )
            for k in keys
        ],
        forbidden=goal.forbidden,
        variants=[
            dict(
                id=q.id,
                reason="external"
                if external
                else "assess_preferences"
                if q.bonus
                else "hard_tests_only",
                untested_preferences=[k for k in goal.optional if k not in q.bonus],
                missing_required=[k for k in goal.required if k not in q.fields],
            )
            for q in papers
        ],
    )
