"""Opt-in local synthetic scheduler. No transport, delivery or user-facing API."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import Field

from .context_types import Task
from .models import ID, Closed, local_time
from .shadow_clock import GoalChange, Scan, ShadowClock
from .store import Conflict


class _Ledger(Closed):
    task_id: ID
    task: Task
    changes: list[GoalChange] = Field(max_length=128)
    policy: dict[str, Any] | None

    def events(self) -> dict[tuple[str, str], Any]:
        return {
            **{("row", o.id): o for o in self.task.observations},
            **{("goal", c.at): c for c in self.changes},
        }

    def normalize(self) -> None:
        events = self.events()
        if any(events[("row", o.id)] != o for o in self.task.observations) or any(
            events[("goal", g.at)] != g for g in self.changes
        ):
            raise ValueError("conflicting event identities")
        self.task.observations = list(
            {o.id: o for o in self.task.observations}.values()
        )
        self.changes = list({g.at: g for g in self.changes}.values())

    def additions(self, prior: _Ledger | None) -> list[str]:
        t = self.task
        if t.signal not in {"login", "task_start"} or t.previous_at:
            raise ValueError("expected an initial task")
        scope = "/".join((t.principal, t.recipient, t.purpose))
        if any(o.entity != t.entity or scope not in o.access for o in t.observations):
            raise ValueError("source must project one authorized task")
        events = self.events()
        if len(events) != len(t.observations) + len(self.changes) or any(
            g.at <= t.at for g in self.changes
        ):
            raise ValueError("duplicate event or invalid instruction")
        if prior is None:
            return [t.at]
        if prior.policy != self.policy or prior.task.model_dump(
            exclude={"observations"}
        ) != t.model_dump(exclude={"observations"}):
            raise ValueError("immutable schedule configuration")
        old = prior.events()
        if any(events.get(k) != v for k, v in old.items()):
            raise ValueError("history removal or rewrite")
        return [
            events[k].available_at if k[0] == "row" else events[k].at
            for k in events.keys() - old.keys()
        ]

    def next_due(self, scan: Scan) -> str | None:
        future = [
            o.available_at
            for o in self.task.observations
            if o.available_at > scan.through
        ]
        future.extend(g.at for g in self.changes if g.at > scan.through)
        if scan.next_boundary:
            future.append(scan.next_boundary)
        return min(future, default=None)


@dataclass(frozen=True, slots=True)
class Run:
    stream: str
    scan: Scan | None
    failures: int
    dispatch_allowed: Literal[False] = field(default=False, init=False)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class ShadowRunner:
    """Run one or more trusted tenant loops. Explicit startup, no daemon on import."""

    def __init__(self, path: Path, key: bytes):
        self.clock = ShadowClock(path, key)
        self._cipher = AESGCM(bytes.fromhex(self.clock._tag("schedule", "r33/v1")))
        self._wake = Event()
        with self.clock._transaction(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS shadow_schedule(
                stream TEXT PRIMARY KEY, tenant TEXT NOT NULL, due TEXT,
                failures INTEGER NOT NULL DEFAULT 0, envelope BLOB NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS shadow_due ON shadow_schedule(tenant,due,stream)
                WHERE due IS NOT NULL""")

    def _tenant(self, tenant_id: str) -> str:
        return self.clock._id(tenant_id, "r33", "tenant")

    def _open(self, tenant_id: str, stream: str, data: bytes) -> _Ledger:
        raw = self._cipher.decrypt(data[:12], data[12:], stream.encode())
        ledger = _Ledger.model_validate_json(raw)
        if stream != self.clock._id(tenant_id, ledger.task.principal, ledger.task_id):
            raise ValueError("scope mismatch")
        return ledger

    def submit(
        self,
        tenant_id: str,
        task_id: str,
        start: Task,
        *,
        changes: Sequence[GoalChange] = (),
        policy: dict[str, Any] | None = None,
    ) -> bool:
        """Register an initial ledger or append via a complete superset. Idempotent."""
        ledger = _Ledger.model_validate_json(
            _Ledger(
                task_id=task_id, task=start, changes=list(changes), policy=policy
            ).model_dump_json()
        )
        ledger.normalize()
        stream = self.clock._id(tenant_id, ledger.task.principal, task_id)
        tenant = self._tenant(tenant_id)
        with self.clock._transaction(write=True) as db:
            row = db.execute(
                "SELECT envelope,due FROM shadow_schedule WHERE stream=? AND tenant=?",
                (stream, tenant),
            ).fetchone()
            state = db.execute(
                "SELECT through FROM shadow_stream WHERE stream=?", (stream,)
            ).fetchone()
            if state and not row:
                raise ValueError("direct stream cannot be adopted")
            additions = ledger.additions(
                self._open(tenant_id, stream, row[0]) if row else None
            )
            if not additions:
                return False
            due = max(
                ledger.task.at, min(additions), state[0] if state else ledger.task.at
            )
            if row and row[1]:
                due = min(due, row[1])
            nonce = os.urandom(12)
            envelope = nonce + self._cipher.encrypt(
                nonce, ledger.model_dump_json().encode(), stream.encode()
            )
            db.execute(
                """INSERT INTO shadow_schedule(stream,tenant,due,envelope) VALUES(?,?,?,?)
                ON CONFLICT(stream) DO UPDATE SET due=excluded.due,envelope=excluded.envelope""",
                (stream, tenant, due, envelope),
            )
        self._wake.set()
        return True

    def stats(self, tenant_id: str) -> dict[str, int]:
        with self.clock._transaction(write=False) as db:
            count, scheduled, retrying = db.execute(
                "SELECT count(*),count(due),count(CASE WHEN failures>0 THEN 1 END) FROM shadow_schedule WHERE tenant=?",
                (self._tenant(tenant_id),),
            ).fetchone()
            return dict(registered=count, scheduled=scheduled, retrying=retrying)

    def next_due(self, tenant_id: str) -> str | None:
        """Internal scheduler deadline. Never send this to the evaluator or user."""
        with self.clock._transaction(write=False) as db:
            row = db.execute(
                "SELECT due FROM shadow_schedule WHERE tenant=? AND due IS NOT NULL ORDER BY due LIMIT 1",
                (self._tenant(tenant_id),),
            ).fetchone()
            return row[0] if row else None

    def _one(
        self, db: sqlite3.Connection, tenant_id: str, stream: str, end: str
    ) -> Run | None:
        # Recheck after taking the SQLite writer lock. Another process may have
        # completed or postponed this task since the due-list read.
        row = db.execute(
            "SELECT envelope,failures FROM shadow_schedule WHERE stream=? AND tenant=? AND due<=?",
            (stream, self._tenant(tenant_id), end),
        ).fetchone()
        if not row:
            return None
        db.execute("SAVEPOINT task_scan")
        try:
            ledger = self._open(tenant_id, stream, row[0])
            scan = self.clock._scan(
                tenant_id,
                ledger.task_id,
                ledger.task,
                until=end,
                changes=ledger.changes,
                policy=ledger.policy,
                queue_db=db,
            )
            due = ledger.next_due(scan)
        except (
            ValueError,
            TypeError,
            OSError,
            Conflict,
            RuntimeError,
            LookupError,
            InvalidTag,
            ArithmeticError,
        ):
            db.execute("ROLLBACK TO task_scan")
            db.execute("RELEASE task_scan")
            failed = row[1] + 1
            retry = datetime.fromisoformat(end) + timedelta(
                seconds=min(60, 2 ** min(failed - 1, 6))
            )
            db.execute(
                "UPDATE shadow_schedule SET failures=?,due=? WHERE stream=?",
                (failed, retry.isoformat(), stream),
            )
            return Run(stream, None, failed)
        db.execute("RELEASE task_scan")
        db.execute(
            "UPDATE shadow_schedule SET failures=0,due=? WHERE stream=?", (due, stream)
        )
        return Run(stream, scan, 0)

    def tick(self, tenant_id: str, until: str, *, limit: int = 64) -> tuple[Run, ...]:
        """Bounded catch-up using an injected host time. No due task means no scan."""
        if type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("batch must contain from 1 to 512 tasks")
        end = local_time(until)
        with self.clock._transaction(write=False) as db:
            rows = db.execute(
                "SELECT stream FROM shadow_schedule WHERE tenant=? AND due<=? ORDER BY due,stream LIMIT ?",
                (self._tenant(tenant_id), end, limit),
            ).fetchall()
        outcomes = []
        for (stream,) in rows:
            with self.clock._transaction(write=True) as db:
                run = self._one(db, tenant_id, stream, end)
                if run:
                    outcomes.append(run)
        return tuple(outcomes)

    def serve(
        self,
        tenant_id: str,
        stop: Event,
        *,
        now: Callable[[], str] = _now,
        heartbeat: float = 1.0,
        limit: int = 64,
    ) -> None:
        """Blocking worker. Local writes wake it. Heartbeats pick up other writers."""
        if not 0 < heartbeat <= 30:
            raise ValueError("invalid worker heartbeat")
        while not stop.is_set():
            self._wake.clear()
            current = local_time(now())
            self.tick(tenant_id, current, limit=limit)
            due = self.next_due(tenant_id)
            wait = heartbeat
            if due:
                wait = min(
                    wait,
                    max(
                        0.0,
                        (
                            datetime.fromisoformat(due)
                            - datetime.fromisoformat(current)
                        ).total_seconds(),
                    ),
                )
            if not stop.is_set():
                self._wake.wait(wait)
