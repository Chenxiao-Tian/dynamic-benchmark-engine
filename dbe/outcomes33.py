"""Offline, pre-assigned synthetic service outcomes, independent of the examiner.

No enrollment, dispatch, human approval, or production decision is performed.
An unanswered slot stays in its original arm. Rates are by assigned subject.
"""

from __future__ import annotations

from collections import Counter
from math import ceil
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from .context_profiles import SceneName
from .models import Closed, Time
from .wire import digest

Token = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Arm = Literal["control", "single", "portfolio"]
ARMS: tuple[Arm, ...] = ("control", "single", "portfolio")


class Assignment(Closed):
    subject: Token
    event: Token
    tenant: Token
    policy: Token
    scene: SceneName
    arm: Arm
    at: Time


class Registry(Closed):
    mode: Literal["synthetic_only"]
    study: Token
    closes: Time
    assignments: list[Assignment] = Field(min_length=3, max_length=50000)

    @model_validator(mode="after")
    def enroll(self) -> Self:
        subjects: dict[str, tuple[str, Arm]] = {}
        versions: dict[tuple[str, str, Arm], str] = {}
        events: set[str] = set()
        for x in self.assignments:
            if x.at >= self.closes or x.event in events:
                raise ValueError("invalid enrollment")
            events.add(x.event)
            cohort = (x.tenant, x.arm)
            if subjects.setdefault(x.subject, cohort) != cohort:
                raise ValueError("subject crosses tenant or arm")
            if versions.setdefault((x.tenant, x.scene, x.arm), x.policy) != x.policy:
                raise ValueError("mixed policy versions in stratum")
        if {v[1] for v in subjects.values()} != set(ARMS):
            raise ValueError("unregistered arm")
        return self

    def anchor(self) -> str:
        return digest(self.model_dump())


class Observation33(Closed):
    registration: Token
    assignment: Token
    receipt: Token
    recorded: Time
    disposition: Literal["completed", "failed", "declined", "clarified", "unknown"]
    # A technical receipt does not substitute for the external outcome.
    success: bool | None = None
    corrections: int | None = Field(default=None, ge=0, le=1000)
    cost_micros: int | None = Field(default=None, ge=0, le=10**12)
    elapsed_ms: int | None = Field(default=None, ge=0, le=604800000)
    incident: bool | None = None

    @model_validator(mode="after")
    def coherent(self) -> Self:
        if self.disposition == "unknown" and self.success is not None:
            raise ValueError("uncertain receipt cannot establish outcome")
        if self.disposition in ("declined", "clarified", "failed") and self.success:
            raise ValueError("impossible success")
        return self


def _avg(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 8) if xs else None


def _describe(slots: list[tuple[Assignment, Observation33 | None]]) -> dict[str, Any]:
    users: dict[str, list[tuple[int, int]]] = {}
    rows = [r for _, r in slots if r is not None]
    for x, r in slots:
        y = r.success if r else None
        users.setdefault(x.subject, []).append((int(y is True), int(y is not False)))
    latency = sorted(r.elapsed_ms for r in rows if r.elapsed_ms is not None)
    fee = [r.cost_micros for r in rows if r.cost_micros is not None]
    corrected = [r.corrections for r in rows if r.corrections is not None]
    n = len(slots)
    wins = sum(r.success is True for r in rows)
    unknown = n - sum(r.success is not None for r in rows)
    bounds = [
        _avg([sum(x[i] for x in vals) / len(vals) for vals in users.values()])
        for i in (0, 1)
    ]
    return dict(
        assigned=n,
        subjects=len(users),
        received=len(rows),
        dispositions=dict(Counter(r.disposition for r in rows)),
        absent=n - len(rows),
        success=wins,
        unknown_outcomes=unknown,
        success_bounds=bounds,
        subject_mean_success=bounds[0] if not unknown else None,
        observed_incidents=sum(r.incident is True for r in rows),
        unknown_incidents=n - sum(r.incident is not None for r in rows),
        missing_cost=n - len(fee),
        missing_latency=n - len(latency),
        missing_corrections=n - len(corrected),
        cost_per_success_micros=round(sum(fee) / wins, 4)
        if wins and not unknown and len(fee) == n
        else None,
        latency_p95_ms=latency[ceil(0.95 * n) - 1] if len(latency) == n else None,
        corrected_events=sum(v > 0 for v in corrected) if len(corrected) == n else None,
    )


def audit(
    registry: Registry, anchor: str, evidence: list[Observation33]
) -> dict[str, Any]:
    """One final receipt per assigned slot. No post hoc reassignment or imputation."""
    plan = Registry.model_validate(registry.model_dump())
    if plan.anchor() != anchor or len(evidence) > 100000:
        raise ValueError("registration mismatch")
    slots = {digest(row.model_dump()): row for row in plan.assignments}
    taken: dict[str, Observation33] = {}
    receipts: set[str] = set()
    for supplied in evidence:
        obj = Observation33.model_validate(supplied.model_dump())
        if obj.registration != anchor or obj.assignment not in slots:
            raise ValueError("unbound outcome")
        if not slots[obj.assignment].at <= obj.recorded <= plan.closes:
            raise ValueError("outside registered follow-up")
        if taken.get(obj.assignment) == obj:
            continue
        if obj.assignment in taken or obj.receipt in receipts:
            raise ValueError("conflicting outcomes")
        receipts.add(obj.receipt)
        taken[obj.assignment] = obj
    arms: dict[str, dict[str, Any]] = {
        a: _describe([(x, taken.get(k)) for k, x in slots.items() if x.arm == a])
        for a in ARMS
    }
    strata = Counter((x.tenant, x.scene, x.arm) for x in slots.values())
    flags = []
    if any(len({strata[t, s, a] for a in ARMS}) != 1 for t, s, _ in strata):
        flags.append("strata_imbalance")
    for metric in (
        "absent",
        "unknown_outcomes",
        "missing_latency",
        "missing_cost",
        "missing_corrections",
        "unknown_incidents",
        "observed_incidents",
    ):
        if any(x[metric] for x in arms.values()):
            flags.append(metric)
    differences = {}
    for a in ARMS[1:]:
        for b in ("control",) if a == "single" else ("control", "single"):
            y, z = arms[a]["success_bounds"], arms[b]["success_bounds"]
            differences[a + "_minus_" + b] = [
                round(y[0] - z[1], 8),
                round(y[1] - z[0], 8),
            ]
    return dict(
        registration=anchor,
        mode=plan.mode,
        unique_rows=len(taken),
        deduplicated=len(evidence) - len(taken),
        arms=arms,
        observed_difference_bounds=differences,
        issues=flags,
        receipt_table_complete=not any(
            k not in ("observed_incidents", "strata_imbalance") for k in flags
        ),
        production_approved=False,
        real_business_observations=0,
    )
