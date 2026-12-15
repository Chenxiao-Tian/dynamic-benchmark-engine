"""Bounded, local Context integration objects. No raw consumer-supplied grants."""

from typing import Any, Literal

from pydantic import Field, model_validator

from .context_profiles import SceneName
from .context_types import Candidate, Task
from .models import ID, Closed, Observation, Time
from .wire import digest

VERSION = "R3.1"


class Goal(Closed):
    activity: str = "neutral"
    required: list[ID] = Field(default_factory=list)
    optional: list[ID] = Field(default_factory=list)
    forbidden: list[ID] = Field(default_factory=list)
    expected: dict[ID, str] = Field(default_factory=dict)
    unclear: list[str] = Field(default_factory=list)
    reasons: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def disjoint(self) -> "Goal":
        keys = self.required + self.optional + self.forbidden
        if len(keys) != len(set(keys)) or not set(self.expected) <= set(self.required):
            raise ValueError("contradictory goal contract")
        return self


class Binding(Closed):
    tenant_id: ID
    task_id: ID
    revision: int = Field(ge=1)
    scene: SceneName
    principal: ID
    recipient: ID
    entity: ID
    purpose: ID
    policy_version: ID
    grant_version: ID
    snapshot_id: ID
    trace_id: ID
    version: Literal["R3.1"] = "R3.1"


class ProviderRequest(Closed):
    binding: Binding
    at: Time
    allowed: list[ID] = Field(max_length=8)
    observations: list[Observation] = Field(max_length=128)
    limit: int = Field(default=24, ge=1, le=80)


class Batch(Closed):
    binding: Binding
    candidates: list[Candidate] = Field(max_length=80)

    @model_validator(mode="after")
    def unique(self) -> "Batch":
        if len({c.id for c in self.candidates}) != len(self.candidates):
            raise ValueError("duplicate packet identifiers")
        return self


def visible(task: Task) -> list[Observation]:
    scope = "/".join((task.principal, task.recipient, task.purpose))
    return sorted(
        [
            o
            for o in task.observations
            if o.entity == task.entity
            and scope in o.access
            and o.available_at <= task.at
        ],
        key=lambda o: (o.available_at, o.id, digest(o.model_dump())),
    )


def snapshot(task: Task) -> str:
    record = task.model_dump(exclude={"count", "proposals", "observations"})
    record["observations"] = [o.model_dump() for o in visible(task)]
    return digest(record)


class Permit(Closed):
    """Server-side decision. No HTTP endpoint accepts or returns this model."""

    binding: Binding
    task: Task
    allowed: list[ID] = Field(max_length=8)
    plan: dict[str, Any]
    packet: Candidate
    projection: dict[ID, str] = Field(min_length=1, max_length=8)

    @property
    def decision_id(self) -> str:
        return digest(self.model_dump())

    @model_validator(mode="after")
    def bound(self) -> "Permit":
        if self.binding.snapshot_id != snapshot(self.task):
            raise ValueError("snapshot changed")
        if self.binding.scene != self.task.scene or not self.plan.get("plan_id"):
            raise ValueError("missing plan")
        for key in ("principal", "entity", "recipient", "purpose"):
            if getattr(self.binding, key) != getattr(self.task, key) or getattr(
                self.binding, key
            ) != getattr(self.packet, key):
                raise ValueError("scope changed")
        return self
