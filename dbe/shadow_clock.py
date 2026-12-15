"""Local, replay-only scheduler for append-only synthetic task histories.

The source is responsible for retaining and resupplying the complete history.
Direct scans store only fingerprints and decision metadata. The optional R3.3
runner also stores encrypted synthetic inputs for its own registered streams.
No delivery, candidate, scheduler thread or network interface is available.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import exam
from .context_types import Brief, Requirements, Task
from .models import ID, Closed, Time, local_time
from .task_coordinator import changes_due, revision_pair
from .wire import digest


class GoalChange(Closed):
    """Operator instruction effective at this instant, never before it."""

    at: Time
    brief: Brief = ""
    requirements: Requirements | None = None


class _Stream(Closed):
    tenant_id: ID
    principal: ID
    task_id: ID


@dataclass(frozen=True, slots=True)
class Decision:
    generation: int
    at: str
    signal: str
    action: str
    reason: str
    status: str
    exam_reason: str
    revision: int
    fingerprint: str
    rubric_fingerprint: str | None
    proposed: int
    distinct_eligible: int
    margin: int | None
    dispatch_allowed: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True, slots=True)
class Scan:
    through: str
    generation: int
    revision: int
    decisions: tuple[Decision, ...]
    rebuilt: bool
    next_boundary: str | None
    dispatch_allowed: Literal[False] = field(default=False, init=False)


_DDL = """
CREATE TABLE IF NOT EXISTS shadow_meta(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), key_check TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS shadow_stream(
    stream TEXT PRIMARY KEY, config TEXT NOT NULL, through TEXT NOT NULL,
    generation INTEGER NOT NULL, revision INTEGER NOT NULL, last_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS shadow_seen(
    stream TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(stream,tag));
CREATE TABLE IF NOT EXISTS shadow_decision(
    stream TEXT NOT NULL, generation INTEGER NOT NULL, at TEXT NOT NULL,
    signal TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL,
    status TEXT NOT NULL, exam_reason TEXT NOT NULL, revision INTEGER NOT NULL,
    fingerprint TEXT NOT NULL, rubric_fingerprint TEXT,
    proposed INTEGER NOT NULL, distinct_eligible INTEGER NOT NULL,
    margin INTEGER, PRIMARY KEY(stream,generation,at));
"""


class ShadowClock:
    """One SQLite writer per poll. Reopen the same file and key to resume."""

    def __init__(self, path: Path, key: bytes) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("a stable private key of at least 32 bytes is required")
        if not isinstance(path, Path) or str(path) == ":memory:":
            raise ValueError("a persistent local path is required")
        self._path = path.absolute()
        self._key = key
        with closing(sqlite3.connect(self._path, timeout=15)) as db, db:
            db.executescript("BEGIN IMMEDIATE;" + _DDL)
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if tables - {"shadow_schedule"} != {
                "shadow_meta",
                "shadow_stream",
                "shadow_seen",
                "shadow_decision",
            }:
                raise ValueError("use a separate shadow clock database")
            db.execute(
                "INSERT OR IGNORE INTO shadow_meta VALUES (1, ?)",
                (self._tag("key", "shadow-clock/v1"),),
            )
            self._check_key(db)

    def _tag(self, kind: str, value: Any) -> str:
        raw = json.dumps([kind, value], sort_keys=True, allow_nan=False).encode()
        return hmac.new(self._key, raw, hashlib.sha256).hexdigest()

    def _check_key(self, db: sqlite3.Connection) -> None:
        row = db.execute(
            "SELECT key_check FROM shadow_meta WHERE singleton=1"
        ).fetchone()
        if not row or not hmac.compare_digest(
            row[0], self._tag("key", "shadow-clock/v1")
        ):
            raise ValueError("shadow clock identity changed")

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, timeout=15)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check_key(db)
            yield db

    def _id(self, tenant_id: str, principal: str, task_id: str) -> str:
        scope = _Stream(tenant_id=tenant_id, principal=principal, task_id=task_id)
        return self._tag("stream", scope.model_dump())

    def history(
        self,
        tenant_id: str,
        principal: str,
        task_id: str,
        *,
        all_generations: bool = False,
    ) -> tuple[Decision, ...]:
        """Read the current timeline, or all generations including superseded ones."""
        stream = self._id(tenant_id, principal, task_id)
        with self._transaction(write=False) as db:
            records = db.execute(
                """SELECT d.generation,d.at,d.signal,d.action,d.reason,d.status,
                          d.exam_reason,d.revision,d.fingerprint,d.rubric_fingerprint,
                          d.proposed,d.distinct_eligible,d.margin
                   FROM shadow_decision d JOIN shadow_stream s ON d.stream=s.stream
                   WHERE d.stream=? AND (? OR d.generation=s.generation)
                   ORDER BY d.generation,d.at""",
                (stream, all_generations),
            )
            return tuple(Decision(*row) for row in records)

    def scan(
        self,
        tenant_id: str,
        task_id: str,
        start: Task,
        *,
        until: str,
        changes: Sequence[GoalChange] = (),
        policy: dict[str, Any] | None = None,
    ) -> Scan:
        """Scan a complete ledger through 'until', inclusive, in one transaction.

        Repeated polls are empty. Delayed additions behind the watermark cause
        a new audit generation. Removing or rewriting visible input is rejected.
        Replay uses the prior decision time, never a polling-time approximation.
        """
        return self._scan(
            tenant_id, task_id, start, until=until, changes=changes, policy=policy
        )

    def _scan(
        self,
        tenant_id: str,
        task_id: str,
        start: Task,
        *,
        until: str,
        changes: Sequence[GoalChange],
        policy: dict[str, Any] | None,
        queue_db: sqlite3.Connection | None = None,
    ) -> Scan:
        """Runner supplies its own transaction for atomic queue and ledger writes."""
        task = Task.model_validate(start.model_dump())
        end = local_time(until)
        if (
            task.signal not in {"login", "task_start"}
            or task.previous_at
            or end < task.at
        ):
            raise ValueError("use an initial task and a clock at or after its start")
        if len(changes) > 128:
            raise ValueError("goal ledger too large")
        stream = self._id(tenant_id, task.principal, task_id)
        policy = json.loads(json.dumps(policy, allow_nan=False))
        config = self._tag(
            "config", [stream, task.model_dump(exclude={"observations"}), policy]
        )
        scope = "/".join((task.principal, task.recipient, task.purpose))
        visible = {
            self._tag("row", [stream, o.model_dump()]): o
            for o in task.observations
            if o.entity == task.entity and scope in o.access and o.available_at <= end
        }
        rows = sorted(
            visible.values(),
            key=lambda o: (o.available_at, o.id, digest(o.model_dump())),
        )
        seen = {k: o.available_at for k, o in visible.items()}
        # Offer a wake-up hint only for evidence already known at the poll.
        # Neither future arrivals nor unreceived instructions can leak through it.
        next_boundary = min(
            (
                bound
                for row in rows
                for bound in (row.valid_from, row.valid_to)
                if bound and bound > end
            ),
            default=None,
        )
        instructions: dict[str, GoalChange] = {}
        for raw in changes:
            change = GoalChange.model_validate(raw.model_dump())
            if change.at > end:
                continue
            if (
                change.at <= task.at
                or instructions.setdefault(change.at, change) != change
            ):
                raise ValueError("one distinct goal per instant after start")
            seen[self._tag("goal", [stream, change.model_dump()])] = change.at

        with (
            nullcontext(queue_db)
            if queue_db is not None
            else self._transaction(write=True)
        ) as db:
            if (
                queue_db is None
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='shadow_schedule'"
                ).fetchone()
                and db.execute(
                    "SELECT 1 FROM shadow_schedule WHERE stream=?", (stream,)
                ).fetchone()
            ):
                raise ValueError("scheduled stream belongs to ShadowRunner")
            current = db.execute(
                "SELECT config,through,generation,revision,last_at FROM shadow_stream WHERE stream=?",
                (stream,),
            ).fetchone()
            generation, revision, previous = 1, 0, None
            through = None
            rebuilt = False
            known = {
                r[0]
                for r in db.execute(
                    "SELECT tag FROM shadow_seen WHERE stream=?", (stream,)
                )
            }
            if current:
                old_config, through, generation, revision, previous = current
                if end < through or old_config != config or known - seen.keys():
                    raise ValueError(
                        "regressive clock, changed configuration or truncated history"
                    )
                if any(seen[tag] <= through for tag in seen.keys() - known):
                    rebuilt = True
                    generation += 1
                    revision, previous, through = 0, None, None

            schedule: dict[str, str] = {}
            if through is None:
                schedule[task.at] = task.signal
            schedule.update(
                changes_due(rows, task.entity, scope, through or task.at, end)
            )
            goal = GoalChange(
                at=task.at, brief=task.brief, requirements=task.requirements
            )
            for at, change in sorted(instructions.items()):
                if through is not None and at <= through:
                    goal = change
                else:
                    schedule[at] = "goal"
            emitted: list[Decision] = []
            for at, signal in sorted(schedule.items()):
                active = instructions.get(at, goal)
                step = Task.model_validate(
                    dict(
                        task.model_dump(exclude={"observations"}),
                        signal=signal,
                        at=at,
                        previous_at=previous,
                        brief=active.brief,
                        requirements=active.requirements,
                        previous_brief=goal.brief
                        if previous and goal.requirements is None
                        else None,
                        previous_requirements=goal.requirements if previous else None,
                        observations=[
                            o.model_dump() for o in rows if o.available_at <= at
                        ],
                    )
                )
                frozen = exam.freeze(step, policy=policy)
                result = frozen.inspect()
                trigger = result["trigger"]
                _, revision = revision_pair(revision, trigger)
                details = result["diagnostics"]
                comparison = details.get("comparison", {})
                rubric = result["rubric"]
                record = Decision(
                    generation,
                    at,
                    signal,
                    trigger["action"],
                    trigger["reason"],
                    result["status"],
                    result["reason"],
                    revision,
                    self._tag("exam", [stream, frozen.exam_id]),
                    self._tag("rubric", [stream, rubric["items"], rubric["guards"]])
                    if rubric
                    else None,
                    details.get("proposed", 0),
                    comparison.get("distinct_eligible", 0),
                    comparison.get("margin"),
                )
                db.execute(
                    "INSERT INTO shadow_decision VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        stream,
                        generation,
                        at,
                        signal,
                        record.action,
                        record.reason,
                        record.status,
                        record.exam_reason,
                        revision,
                        record.fingerprint,
                        record.rubric_fingerprint,
                        record.proposed,
                        record.distinct_eligible,
                        record.margin,
                    ),
                )
                emitted.append(record)
                previous, goal = at, active

            db.executemany(
                "INSERT INTO shadow_seen VALUES (?,?)",
                [(stream, tag) for tag in sorted(seen.keys() - known)],
            )
            db.execute(
                """INSERT INTO shadow_stream VALUES (?,?,?,?,?,?)
                   ON CONFLICT(stream) DO UPDATE SET through=excluded.through,
                   generation=excluded.generation, revision=excluded.revision,
                   last_at=excluded.last_at""",
                (stream, config, end, generation, revision, previous),
            )
            return Scan(
                end, generation, revision, tuple(emitted), rebuilt, next_boundary
            )
