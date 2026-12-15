"""Stateless post-decision audit. Reviewer-supplied labels never enter selection.

Each pair uses the same case and rubric. Only field names are accepted. Field
coverage cannot establish correct values, valid evidence or real task success.
Rewards are sensitivity analyses using explicit weights, never policy updates.
"""

from __future__ import annotations

from collections import Counter
from math import fsum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, model_validator

from .models import Closed

Row = dict[str, Any]


def _unique(names: list[str]) -> list[str]:
    if len(set(names)) != len(names):
        raise ValueError("duplicate field")
    return names


Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")]
Names = Annotated[list[Name], Field(max_length=24), AfterValidator(_unique)]
Amount = Annotated[float, Field(ge=0, le=1_000_000)]


class Weights(Closed):
    """Illustrative values. All penalties are nonnegative, in success utility units."""

    success: Amount = 1.0
    failure: Amount = 1.0
    abstain: Amount = 0.2
    timeout: Amount = 0.5
    correction: Amount = 0.0
    per_second: Amount = 0.0
    per_cost: Amount = 0.0


class Outcome(Closed):
    """Observed outcome. Omit paper on paperless policies. Use [] for no selection."""

    paper: Names | None = None
    status: Literal["delivered", "abstain", "timeout"]
    fields: Names = Field(default_factory=list)
    success: bool | None = None
    corrections: int | None = Field(default=None, ge=0, le=1_000_000)
    latency_ms: int | None = Field(default=None, ge=0, le=604_800_000)
    cost: Amount | None = None

    @model_validator(mode="after")
    def coherent(self) -> Outcome:
        if (self.status == "delivered") != bool(self.fields):
            raise ValueError("only delivered cases must include fields")
        if self.status != "delivered" and self.success is not None:
            raise ValueError("business success is inapplicable without delivery")
        return self


class ReviewedCase(Closed):
    """Opaque case code and independently judged constraints for both arms."""

    id: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")]
    required: Names = Field(min_length=1)
    forbidden: Names
    trial: Outcome
    control: Outcome | None = None

    @model_validator(mode="after")
    def compatible(self) -> ReviewedCase:
        if set(self.required).intersection(self.forbidden):
            raise ValueError("review labels conflict")
        return self


class ReviewBatch(Closed):
    records: list[ReviewedCase] = Field(min_length=1, max_length=1024)
    weights: Weights = Field(default_factory=Weights)

    @model_validator(mode="after")
    def matched(self) -> ReviewBatch:
        if len({r.id for r in self.records}) != len(self.records):
            raise ValueError("duplicate review id")
        if len({r.control is None for r in self.records}) != 1:
            raise ValueError("include a control for every case or none")
        return self


def _coverage(case: ReviewedCase, fields: list[str]) -> Row:
    required, actual = set(case.required), set(fields)
    banned = actual.intersection(case.forbidden)
    return dict(
        missing=sorted(required - actual),
        extra=sorted(actual - required),
        forbidden=sorted(banned),
        coverage=len(required & actual) / len(required),
        complete=required <= actual and not banned,
        exact=required == actual,
    )


def _audit(case: ReviewedCase, arm: Outcome, w: Weights) -> Row:
    paper = _coverage(case, arm.paper) if arm.paper is not None else None
    delivery = _coverage(case, arm.fields) if arm.status == "delivered" else None
    blocked = any(x and x["forbidden"] for x in (paper, delivery))
    missing = []
    business = "not_applicable"
    if delivery is not None:
        business = (
            "unassessed"
            if arm.success is None
            else ("success" if arm.success else "failure")
        )
        if arm.success is None:
            missing.append("success")
        # Label coverage is independently measurable; business feedback is not inferred.
        base = w.success if delivery["complete"] and arm.success else -w.failure
    else:
        base = -w.timeout if arm.status == "timeout" else -w.abstain
    terms = [base]
    for name, weight, value in (
        ("corrections", w.correction, arm.corrections),
        ("latency_ms", w.per_second / 1000, arm.latency_ms),
        ("cost", w.per_cost, arm.cost),
    ):
        if value is not None:
            terms.append(-weight * value)
        elif weight:
            missing.append(name)
    return dict(
        paper=paper,
        delivery=delivery,
        status=arm.status,
        business=business,
        blocked=blocked,
        missing_feedback=missing,
        reward=None if blocked or missing else round(fsum(terms), 12),
    )


def _summary(rows: list[Row]) -> Row:
    totals = Counter(r["status"] for r in rows)
    business = Counter(r["business"] for r in rows)
    rewards = [r["reward"] for r in rows if r["reward"] is not None]
    summary: Row = dict(
        cases=len(rows),
        blocked=sum(r["blocked"] for r in rows),
        delivered=totals["delivered"],
        abstain=totals["abstain"],
        timeout=totals["timeout"],
        business={
            k: business[k]
            for k in ("success", "failure", "unassessed", "not_applicable")
        },
        assessed=len(rewards),
        mean_reward=fsum(rewards) / len(rows) if len(rewards) == len(rows) else None,
    )
    for k in ("paper", "delivery"):
        judged = [r[k] for r in rows if r[k] is not None]
        exact = sum(j["exact"] for j in judged)
        summary[k] = dict(
            reviewed=len(judged),
            complete=sum(j["complete"] for j in judged),
            exact=exact,
            exact_rate=exact / len(judged) if judged else None,
            forbidden=sum(bool(j["forbidden"]) for j in judged),
            mean_coverage=fsum(j["coverage"] for j in judged) / len(judged)
            if judged
            else None,
        )
    return summary


def _paired(records: list[Row]) -> Row:
    deltas = []
    blocked = 0
    for r in records:
        trial, control = r["trial"], r["control"]
        if trial["blocked"] or control["blocked"]:
            blocked += 1
        elif trial["reward"] is not None and control["reward"] is not None:
            deltas.append(round(trial["reward"] - control["reward"], 12))
    return dict(
        pairs=len(records),
        blocked=blocked,
        unassessed=len(records) - len(deltas) - blocked,
        wins=sum(d > 0 for d in deltas),
        losses=sum(d < 0 for d in deltas),
        ties=deltas.count(0),
        mean_delta=fsum(deltas) / len(records) if len(deltas) == len(records) else None,
    )


def assess(batch: ReviewBatch) -> Row:
    """Never average away a violation or silently drop missing feedback."""
    records: list[Row] = [
        dict(
            id=c.id,
            trial=_audit(c, c.trial, batch.weights),
            control=_audit(c, c.control, batch.weights) if c.control else None,
        )
        for c in batch.records
    ]
    trial = _summary([r["trial"] for r in records])
    control = (
        _summary([r["control"] for r in records]) if records[0]["control"] else None
    )
    return dict(
        scope="offline_reviewer_labels",
        automatic_tuning=False,
        blocked=bool(trial["blocked"] or (control and control["blocked"])),
        weights=batch.weights.model_dump(),
        trial=trial,
        control=control,
        paired=_paired(records) if control else None,
        records=records,
    )
