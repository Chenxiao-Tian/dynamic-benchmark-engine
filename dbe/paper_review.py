"""R3.1 paper admission. Only the sealed rubric can proceed to package grading."""

from collections import Counter
from typing import Any

from . import engine, grading, oracle
from .check_budget import CheckBudget
from .context_profiles import PROFILES
from .context_types import Paper, Task
from .question_alignment import alignment_issue, render_context_question
from .r3_contract import VERSION, Goal
from .requirement_review import RULES, inspect_goal, snapshot
from .wire import digest

Row = dict[str, Any]
POLICY = "c2-paper/1"
# Preset design weights. No outcomes, candidates or downstream scores are inputs.
_SCORING: Row = {
    "coverage": 10,
    "preference": 2,
    "redundancy": -4,
    "verification": -1,
    "tie_break": ["fields", "bonus", "id"],
    "minimum_coverage": 1.0,
    "maximum_vetoes": 0,
    "source": "preset",
}


def _assess(p: Paper, t: Task, audit: Goal, facts: Row) -> Row:
    labels = PROFILES[t.scene].labels
    required, optional = set(audit.required), set(audit.optional)
    hard, bonus = set(p.fields), set(p.bonus)
    asked = hard | bonus
    issues: dict[str, list[str]] = {}

    def reject(code: str, keys: set[str]) -> None:
        if keys:
            issues[code] = [k for k in labels if k in keys]

    fields = [k for k in labels if k in hard]
    extras = [k for k in labels if k in bonus]
    prompt = None
    if asked - set(labels) or not fields or len(asked) != len(p.fields) + len(p.bonus):
        issues["invalid_fields"] = []
    else:
        scope = dict(family=t.scene, recipient=t.recipient, purpose=t.purpose)
        canonical = dict(scope, fields=fields)
        submitted = dict(scope, fields=p.fields)
        prompt = render_context_question(canonical)
        if alignment_issue(canonical, prompt) or (
            p.question is not None
            and (
                p.question != render_context_question(submitted)
                or alignment_issue(submitted, p.question)
            )
        ):
            issues["question_mismatch"] = []
    if audit.unclear:
        issues["constraint_conflict"] = [k for k in labels if k in audit.unclear]
    reject("missing", required - hard)
    reject("forbidden", asked & set(audit.forbidden))
    reject("promoted", hard & optional)
    reject("unrelated", hard - required - optional - set(audit.forbidden))
    reject("unrelated_bonus", bonus - optional - set(audit.forbidden))
    for key in labels:
        if key not in asked or key not in facts:
            continue
        fact = facts[key]
        if fact["status"] != "known":
            issues.setdefault("evidence_" + fact["status"], []).append(key)
        elif not _answerable(fact):
            issues.setdefault("unanswerable", []).append(key)
    # No score can compensate for a veto. The verification cost is one
    # field-level check per claim, not a measurement of runtime or dollars.
    breakdown = {
        "coverage": len(hard & required) * _SCORING["coverage"],
        "preference": len(bonus & optional) * _SCORING["preference"],
        "redundancy": len(asked - required - optional) * _SCORING["redundancy"],
        "verification": len(asked) * _SCORING["verification"],
    }
    return dict(
        id=p.id,
        fields=fields,
        bonus=extras,
        question=prompt,
        issues=issues,
        reason=",".join(issues) or "eligible",
        selected=False,
        eligible=not issues,
        breakdown=breakdown,
        score=0 if issues else sum(breakdown.values()),
    )


def _answerable(fact: Row) -> bool:
    # The stricter package Claim schema must be able to express a legal proof.
    return bool(
        fact["status"] == "known"
        and fact["value"]
        and len(fact["value"]) <= 1000
        and any(0 < len(path) <= 16 for path in fact["proofs"])
    )


def _comparison(rows: list[Row]) -> Row:
    """Account for repeated drafts without counting them as independent choices.

    Compare the winning rubric with the strongest *different* eligible
    alternative. Keep this report outside the plan hash and the provider API.
    """
    valid = [row for row in rows if row["eligible"]]
    unique: dict[tuple[tuple[str, ...], tuple[str, ...]], Row] = {}
    for row in valid:
        unique.setdefault((tuple(row["fields"]), tuple(row["bonus"])), row)
    report: Row = dict(
        distinct_eligible=len(unique),
        duplicate_eligible=len(valid) - len(unique),
        decision="no_selection",
    )
    if not valid or not valid[0]["selected"]:
        return report
    best = valid[0]
    report.update(winner=best["id"], decision="only_eligible_rubric")
    if len(unique) < 2:
        return report
    other = list(unique.values())[1]
    margin = best["score"] - other["score"]
    report.update(
        alternative=other["id"],
        margin=margin,
        decision="higher_score" if margin else "stable_tie_break",
        delta={
            name: value - other["breakdown"][name]
            for name, value in best["breakdown"].items()
        },
    )
    return report


def _native(t: Task, fields: list[str], facts: Row) -> Row:
    scenario = snapshot(t, fields)
    checks = engine.build(scenario, strategy="static", detector=False)["tasks"]
    if len(checks) != 1:
        raise ValueError("native_task_count")
    check = checks[0]
    if (
        check["at"] != t.at
        or check["valid_at"] != t.at
        or check["status"] != "VALIDATED"
        or check["reference"]["fields"] != {k: facts[k] for k in fields}
        or not all(
            check["validation"]["checks"].get(k) is True for k in grading.REQUIRED
        )
    ):
        raise ValueError("native_validation")
    return check


def review(
    task: Task, audit: Goal, papers: list[Paper], *, budget: CheckBudget | None = None
) -> Row:
    """Rebuild and seal the independent checklist before opening the proposals.

    Diagnostics are kept out of the selected plan hash. Only a validated
    winning paper carries a reference. The caller separately binds tenant,
    revision, grant, policy version, and trace in the R3.1 scope envelope.
    """
    actual = inspect_goal(task)
    scope = task.model_dump(
        include={"scene", "entity", "principal", "recipient", "purpose", "at"}
    )
    instruction = task.model_dump(
        include={"brief", "requirements", "previous_requirements", "previous_at"}
    )
    audit_id = digest([RULES, scope, instruction, actual.model_dump()])
    plan: Row = dict(
        version=VERSION,
        policy=POLICY,
        rules=RULES,
        oracle_version=oracle.VERSION,
        authority=oracle.POLICY,
        grader=grading.VERSION,
        engine=engine.VERSION,
        audit_id=audit_id,
        at=task.at,
        scoring=dict(_SCORING, tie_break=list(_SCORING["tie_break"])),
        required=actual.required,
        forbidden=actual.forbidden,
        optional=[],
        selected=[],
        reference={},
        papers=[],
    )
    if budget is not None:
        budget.validate_scene(task)
        plan["policy"] = "c2-budget/1"
        plan["scoring"].update(
            source="offline_verification_units",
            budget=budget.model_dump(),
            tie_break=["verification_units", "fields", "bonus", "id"],
        )
    rows: list[Row] = plan["papers"]

    def finish(status: str, reason: str) -> Row:
        plan.update(status=status, reason=reason)
        plan["plan_id"] = digest({k: v for k, v in plan.items() if k != "papers"})
        eligible = sum(r["eligible"] for r in rows)
        reasons = Counter(code for row in rows for code in row["issues"])
        plan["stats"] = dict(
            input="confirmed" if task.requirements else "text",
            pool="submitted" if task.proposals else "generated",
            proposed=len(papers),
            eligible=eligible,
            rejected=len(rows) - eligible,
            unchecked=len(papers) - len(rows),
            reasons=dict(sorted(reasons.items())),
            comparison=_comparison(rows),
        )
        return plan

    if actual != audit:
        return finish("blocked", "audit_mismatch")
    if not actual.required:
        return finish("clarify", "missing_goal")
    try:
        scene = snapshot(task, actual.required + actual.optional)
        reference = oracle.reference(scene, task.at, task.at)
    except ValueError:
        return finish("blocked", "invalid_source")
    if reference["review"]:
        return finish(
            "blocked" if "malformed_policy" in reference["review"] else "clarify",
            "source_review",
        )
    facts = reference["fields"]
    if len(papers) > task.count or len({p.id for p in papers}) != len(papers):
        return finish("blocked", "invalid_pool")
    if task.proposals is not None and (
        {p.id: p for p in task.proposals} != {p.id: p for p in papers}
    ):
        return finish("blocked", "submitted_pool_changed")
    rows.extend(_assess(p, task, actual, facts) for p in papers)
    if budget is not None:
        for row in rows:
            budget.assess(row)
    rows.sort(
        key=lambda row: (
            not row["eligible"],
            -row["score"],
            row.get("verification_units", 0),
            row["fields"],
            row["bonus"],
            row["id"],
        )
    )
    if any(facts[k]["status"] == "withheld" for k in actual.required):
        return finish("blocked", "withheld")
    if actual.unclear:
        return finish("clarify", "constraint_conflict")
    if not all(_answerable(facts[k]) for k in actual.required):
        return finish("clarify", "missing_evidence")
    if not rows or not rows[0]["eligible"]:
        return finish("abstain", "no_eligible_paper")
    winner = rows[0]
    fields, bonus = winner["fields"], winner["bonus"]
    try:
        check = _native(task, fields, facts)
    except ValueError:
        # All surviving papers share exactly the same mandatory question.
        for row in rows:
            if row["eligible"]:
                row["issues"]["native_validation"] = []
                row.update(eligible=False, reason="native_validation", score=0)
        return finish("blocked", "native_validation")
    # Bonus evidence is committed separately without adding bonus fields to the
    # native mandatory question or returning extra values in the answer key.
    plan.update(
        selected=list(fields),
        optional=list(bonus),
        paper_id=winner["id"],
        question=check["question"],
        paper_digest=check["public_digest"],
        reference=check["reference"]["fields"],
        evidence_id=digest(
            [reference["view_digest"], {k: facts[k] for k in fields + bonus}]
        ),
    )
    winner.update(selected=True, reason="highest_eligible_score")
    return finish("waiting", "paper_frozen")
