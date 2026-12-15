"""Closed ingestion schemas and v2 domain records. Dumps are JSON, never Python pickles."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

JSON = dict[str, Any]
ID = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[\w.\-]+$")]


def local_time(raw: str) -> str:
    t = datetime.fromisoformat(raw)
    if t.utcoffset() is None or t.microsecond:
        raise ValueError("explicit offset and whole seconds required")
    return t.astimezone(timezone(timedelta(hours=8))).isoformat()


Time = Annotated[str, AfterValidator(local_time)]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Budget(Closed):
    timeout_ms: int = Field(3000, ge=1, le=30000)
    max_bytes: int = Field(65536, ge=1, le=2_000_000)
    max_tokens: int = Field(16000, ge=1, le=500_000)
    max_calls: int = Field(1, ge=0, le=32)
    max_cost: float = Field(1.0, ge=0, le=100)
    retries: int = Field(0, ge=0, le=3)
    memory_mb: int = Field(256, ge=16, le=2048)
    concurrency: int = Field(1, ge=1, le=16)


class Observation(Closed):
    id: ID
    event_id: ID
    entity: ID
    source: ID
    actor: ID
    revision: int = Field(ge=0, le=2**53 - 1)
    kind: ID
    text: str = Field(min_length=1, max_length=8192)
    occurred_at: Time
    observed_at: Time
    available_at: Time
    valid_from: Time
    valid_to: Time | None = None
    access: list[Annotated[str, Field(max_length=300)]] = Field(
        min_length=1, max_length=32
    )

    @model_validator(mode="after")
    def interval(self) -> Observation:
        if self.valid_to and self.valid_to <= self.valid_from:
            raise ValueError("empty effective interval")
        if self.observed_at < self.occurred_at or self.available_at < self.observed_at:
            raise ValueError("impossible delivery order")
        return self


class Scenario(Closed):
    id: ID
    title: str = Field(min_length=1, max_length=120)
    family: ID
    entity: ID
    question: str = Field(min_length=1, max_length=600)
    fields: list[ID] = Field(min_length=1, max_length=24)
    principal: ID
    recipient: ID
    purpose: ID
    seed: int = Field(ge=0, le=2**53 - 1)
    observations: list[Observation] = Field(max_length=128)
    fixed: list[Time] = Field(min_length=1, max_length=64)
    components: list[ID] = Field(max_length=32)

    @model_validator(mode="after")
    def identity(self) -> Scenario:
        if self.fixed != sorted(set(self.fixed)) or len(set(self.fields)) != len(
            self.fields
        ):
            raise ValueError("duplicate field or unordered checkpoint")
        deliveries = set()
        versions: dict[str, JSON] = {}
        for o in self.observations:
            immutable = o.model_dump(exclude={"id", "observed_at", "available_at"})
            if (
                o.id in deliveries
                or versions.setdefault(o.event_id, immutable) != immutable
            ):
                raise ValueError("delivery collision or changed redelivery")
            deliveries.add(o.id)
        return self


class EvaluationSpec(Closed):
    strategy: Literal[
        "fixed", "static", "dynamic", "coverage", "reserved", "responsive"
    ] = "dynamic"
    detector: bool = True
    budget: Budget = Field(default_factory=lambda: Budget.model_validate({}))
    delay: int = Field(60, ge=0, le=86400)
    quota: int = Field(256, ge=1, le=256)
    valid_times: dict[Time, Time] = Field(default_factory=dict, max_length=64)
    cut: list[str] = Field(default_factory=list, max_length=128)
    channels: list[Literal["negative", "metamorphic", "counterfactual"]] = Field(
        default_factory=list, max_length=3
    )
    difficulty: Literal["all", "multi", "single"] = "all"
    detection: Literal["hybrid", "raw", "structured", "semantic", "rule"] = "hybrid"


class Record(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    schema_version: str = "2.0"


class Entity(Record):
    id: ID
    fields: list[ID]


class Environment(Record):
    id: ID
    entities: list[Entity]
    scenarios: list[Scenario]


class ScenarioRecipe(Record):
    family: ID
    seed: int
    components: list[str]


class ScenarioComponent(Record):
    id: ID
    version: str


class Evidence(Record):
    event_id: ID
    source: ID
    revision: int


class Permission(Record):
    principal: ID
    recipient: ID
    purpose: ID
    fields: list[ID]


class ChangeEvent(Record):
    id: str
    at: Time
    delivery: str
    evidence: list[str]
    fields: list[str]
    kind: str
    positive: bool


class Capability(Record):
    id: str
    failure_mode: str


class EvaluationTarget(Record):
    id: str
    at: Time
    delivery: str
    fields: list[str]
    positive: bool


class Reference(Record):
    fields: JSON
    dependencies: list[str]


class ValidationResult(Record):
    passed: bool
    checks: dict[str, bool]


class TaskCandidate(Record):
    id: str
    at: Time
    valid_at: Time
    question: str
    channel: str
    rationale: str
    capability: str
    failure_mode: str
    budget: Budget


BenchmarkCandidate = TaskCandidate


class BenchmarkRelease(Record):
    id: str
    digest: str
    signature: str
    bundle: JSON


class Attempt(Record):
    invocation: str
    status: str


class Submission(Record):
    fields: JSON


class Verdict(Record):
    passed: bool
    fields: dict[str, bool]
    reasons: list[str]


class Metric(Record):
    name: str
    numerator: float
    denominator: float


class EvaluationRun(Record):
    candidate: str
    rows: list[JSON]
    metrics: JSON
    quality: JSON


class AuditEvent(Record):
    action: str
    reason: str
    at: str


class Artifact(Record):
    digest: str
    size: int
    visibility: Literal["private", "public"]


class ReviewDecision(Record):
    item: str
    reason: str
    decision: Literal["reject", "reviewed"]
