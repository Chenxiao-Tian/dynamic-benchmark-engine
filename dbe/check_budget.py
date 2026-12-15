"""Offline-only sensitivity analysis. Verification units are experimental assumptions."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from .context_profiles import PROFILES
from .context_types import Paper, Task
from .models import ID, Closed
from .wire import digest

Units = Annotated[int, Field(ge=1, le=20)]


class CheckBudget(Closed):
    max_units: int = Field(ge=1, le=160)
    units: dict[ID, Units] = Field(default_factory=dict, max_length=8)

    def cost(self, keys: list[str]) -> int:
        return sum(self.units.get(k, 1) for k in keys)

    def validate_scene(self, t: Task) -> None:
        if set(self.units) - PROFILES[t.scene].labels.keys():
            raise ValueError("unregistered cost dimension")

    def assess(self, row: dict[str, Any]) -> None:
        # The exercise models the cost of checking the selected rubric only.
        keys = row["fields"] + row["bonus"]
        total = self.cost(keys)
        row["verification_units"] = total
        row["breakdown"]["verification"] = -total
        if total > self.max_units:
            row["issues"]["verification_budget"] = keys
            row["reason"] = ",".join(row["issues"])
            row["eligible"] = False
        row["score"] = sum(row["breakdown"].values()) if row["eligible"] else 0

    def seed(self, t: Task, pool: list[Paper]) -> list[Paper]:
        """Include the analytic low-cost challenger even if the pool was truncated.

        One hard set. Bonus value is two, each check costs a positive integer.
        Only unit-cost bonuses improve the objective. Zero marginal benefit
        loses on lower total cost. C2 independently verifies every proposal.
        """
        self.validate_scene(t)
        if not pool or t.proposals is not None:
            return pool
        first = pool[0]
        spare = max(0, self.max_units - self.cost(first.fields))
        bonus = [k for k in first.bonus if self.units.get(k, 1) == 1][:spare]
        if any(p.bonus == bonus for p in pool):
            return pool
        new = Paper(
            id="analytic-"
            + digest([t.scene, first.fields, bonus, self.model_dump()])[:20],
            fields=first.fields,
            bonus=bonus,
            question=first.question,
        )
        return [*pool[: t.count - 1], new]
