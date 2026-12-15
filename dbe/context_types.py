"""Reviewer-only preview boundary. Inputs have no implicit recipient or wildcard ACL."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .context_profiles import PROFILES, SceneName
from .models import ID, Closed, Observation, Time

Brief = Annotated[str, Field(max_length=500)]
Variant = Literal["base", "update", "switch", "revoke", "expired", "noise"]


class Demo(Closed):
    scene: SceneName = "fitness"
    variant: Variant = "update"
    brief: Brief = ""
    count: int = Field(default=50, ge=1, le=56)
    revoke_before_delivery: bool = False
    confirmed: (
        dict[ID, Literal["required", "optional", "forbidden", "ignore"]] | None
    ) = Field(default=None, min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_override(self) -> "Demo":
        if self.confirmed is not None and (
            self.brief
            or "required" not in self.confirmed.values()
            or set(self.confirmed) - set(PROFILES[self.scene].labels)
        ):
            raise ValueError("invalid synthetic reviewer confirmation")
        return self


class Requirements(Closed):
    """Operator-confirmed scope, separate from free text and evidence grants."""

    source: ID
    confirmed_at: Time
    required: list[ID] = Field(min_length=1, max_length=8)
    optional: list[ID] = Field(default_factory=list, max_length=8)
    forbidden: list[ID] = Field(default_factory=list, max_length=8)
    expected: dict[ID, Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=dict, max_length=8
    )

    @model_validator(mode="after")
    def disjoint(self) -> "Requirements":
        keys = self.required + self.optional + self.forbidden
        if len(set(keys)) != len(keys) or set(self.expected) - set(self.required):
            raise ValueError("conflicting or unrequested fields")
        return self


class Paper(Closed):
    """Reviewer proposal. No student answers or externally assigned scores."""

    id: ID
    fields: list[ID] = Field(min_length=1, max_length=8)
    bonus: list[ID] = Field(default_factory=list, max_length=8)
    question: str | None = Field(default=None, min_length=1, max_length=600)

    @model_validator(mode="after")
    def unique(self) -> "Paper":
        if len(set(self.fields + self.bonus)) != len(self.fields) + len(self.bonus):
            raise ValueError("duplicated test dimension")
        return self


class Task(Closed):
    scene: SceneName
    entity: ID
    principal: ID
    recipient: ID
    purpose: ID
    signal: Literal["login", "task_start", "goal", "event", "timer"]
    at: Time
    previous_at: Time | None = None
    previous_brief: Brief | None = None
    brief: Brief = ""
    requirements: Requirements | None = None
    previous_requirements: Requirements | None = None
    proposals: list[Paper] | None = Field(default=None, min_length=1, max_length=56)
    observations: list[Observation] = Field(max_length=128)
    count: int = Field(default=50, ge=1, le=56)

    @model_validator(mode="after")
    def scope(self) -> "Task":
        profile = PROFILES[self.scene]
        if self.proposals:
            if len(self.proposals) > self.count or len(
                {proposal.id for proposal in self.proposals}
            ) != len(self.proposals):
                raise ValueError("duplicate proposal or paper budget exceeded")
            if any(
                set(q.fields + q.bonus) - set(profile.labels) for q in self.proposals
            ):
                raise ValueError("unknown field in proposal")
        if (self.recipient, self.purpose) != (profile.recipient, profile.purpose):
            raise ValueError("unregistered audience")
        if self.signal in {"goal", "event", "timer"} and not self.previous_at:
            raise ValueError("prior clock required")
        if self.previous_at and self.previous_at >= self.at:
            raise ValueError("invalid prior time")
        for definition, clock, brief in [
            (self.requirements, self.at, self.brief),
            (self.previous_requirements, self.previous_at, self.previous_brief),
        ]:
            if definition and (
                not clock
                or definition.confirmed_at > clock
                or brief
                or set(definition.required + definition.optional + definition.forbidden)
                - set(profile.labels)
            ):
                raise ValueError("invalid confirmed task")
        if self.previous_brief is not None and not self.previous_at:
            raise ValueError("missing prior time")
        if (
            self.signal == "goal"
            and self.previous_brief is None
            and self.previous_requirements is None
        ):
            raise ValueError("prior goal required")
        if any("*" in o.access for o in self.observations):
            raise ValueError("explicit scopes required")
        return self


class Claim(Closed):
    status: Literal["known"]
    value: str = Field(min_length=1, max_length=1000)
    evidence: list[ID] = Field(min_length=1, max_length=16)


class Candidate(Closed):
    id: ID
    principal: ID
    recipient: ID
    purpose: ID
    entity: ID
    fields: dict[ID, Claim] = Field(min_length=1, max_length=16)


class Preview(Closed):
    task: Task
    expected_plan_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    candidates: list[Candidate] = Field(max_length=80)
    recheck_at: Time
    updates: list[Observation] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def ordering(self) -> "Preview":
        if (
            self.recheck_at < self.task.at
            or len(self.updates) + len(self.task.observations) > 128
        ):
            raise ValueError("invalid check window")
        if any(
            "*" in row.access or not self.task.at < row.available_at <= self.recheck_at
            for row in self.updates
        ):
            raise ValueError("invalid late arrival")
        if len({p.id for p in self.candidates}) != len(self.candidates):
            raise ValueError("duplicate package identifier")
        return self
