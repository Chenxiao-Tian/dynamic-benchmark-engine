"""Persistent negative grant history. Keep this outside the trigger classifier.

A new decision requires a complete trusted permission history, not just a
positive fact snapshot. Missing withdrawal history cannot implicitly restore
access. Persist only tenant-sealed identities. All write paths share the
tenant transaction lock used by the outbox.
"""

from .context_store import ContextStore, _invalidate, _task
from .context_types import Preview, Task
from .models import Observation
from .oracle import RANK, _read
from .r3_contract import Binding
from .store import Conflict
from .task_trigger import _state


class ScopeContextStore(ContextStore):
    """Opt in when tasks share a common, complete authorization history.

    All writers for the tenant must use this class. Local fixture replays
    with independent simulated histories continue to use ContextStore.
    A withdrawal affects one principal, scene, recipient, entity and
    purpose inside one tenant. Other scopes are independent.
    """


def withheld(task: Task) -> set[str]:
    cells, _ = _state(task, task.at)
    return {key for key, cell in cells.items() if cell.status == "withheld"}


def enforce(
    db: ContextStore,
    b: Binding,
    task: Task,
    at: str,
    updates: list[Observation],
    *,
    decision_id: str | None = None,
) -> bool:
    """Ingest effective controls before replay checks. False means incomplete or newly withdrawn."""
    window = Preview(task=task, recheck_at=at, updates=updates, candidates=[])
    if b.tenant_id != db.tenant_id or any(
        getattr(b, k) != getattr(task, k)
        for k in ("principal", "scene", "recipient", "purpose", "entity")
    ):
        raise Conflict("scope changed")
    scope = "/".join((b.principal, b.recipient, b.purpose))
    active = []
    earlier: set[str] = set()
    arrived: set[str] = set()
    for event in [*task.observations, *window.updates]:
        if (
            event.entity != b.entity
            or scope not in event.access
            or max(event.observed_at, event.available_at, event.valid_from)
            > window.recheck_at
            or RANK.get(event.actor, 0) != 3
        ):
            continue
        op, _ = _read(event.text)
        if op == "撤销授权":
            active.append(
                event.model_dump(
                    exclude={"id", "observed_at", "available_at", "access"}
                )
            )
            effective = max(event.available_at, event.valid_from)
            # A short-lived withdrawal between decision and use invalidates
            # the frozen decision even if the closing snapshot looks identical.
            if effective <= task.at:
                earlier.add(event.event_id)
            elif event.valid_to is None or event.valid_to > effective:
                arrived.add(event.event_id)
    with db.db.transaction(db.tenant_id, True) as tx:
        if decision_id is not None:
            # A late notification may legitimately belong to an older permit.
            # Check the archived decision before it can affect sibling tasks.
            origin = _task(tx, b.task_id, b.revision)
            if (
                not origin
                or origin["status"] != "ready"
                or origin["decision_id"] != decision_id
                or any(origin.get(k) != v for k, v in b.model_dump().items())
            ):
                raise Conflict("stale_revision")
        key = (
            tx.tenant,
            b.task_id,
            tx.seal(
                "r3.scope", [b.principal, b.scene, b.recipient, b.entity, b.purpose]
            ),
        )
        present = {tx.seal("r3.withdrawal", ev) for ev in active}
        shared = isinstance(db, ScopeContextStore)
        if shared:
            rows = tx.all(
                "SELECT DISTINCT event_hash FROM r3_withdrawals WHERE tenant=? AND scope_hash=?",
                tx.tenant,
                key[2],
            )
        else:
            rows = tx.all(
                "SELECT event_hash FROM r3_withdrawals WHERE tenant=? AND task_id=? AND scope_hash=?",
                *key,
            )
        known = {row["event_hash"] for row in rows}
        if present - known:
            if shared:
                # Includes jobs in review as well as ready, queued and in-flight
                # jobs. The tenant write lock also serializes outbox operations.
                live = tx.all(
                    """SELECT task_id,revision FROM r3_tasks WHERE tenant=? AND
                    principal=? AND scene=? AND recipient=? AND entity=? AND
                    purpose=? AND invalidated=0 ORDER BY task_id,revision""",
                    tx.tenant,
                    b.principal,
                    b.scene,
                    b.recipient,
                    b.entity,
                    b.purpose,
                )
                for row in live:
                    _invalidate(tx, row, "revoked")
            else:
                head = _task(tx, b.task_id)
                if head and all(
                    head[k] == getattr(b, k)
                    for k in ("principal", "scene", "recipient", "purpose", "entity")
                ):
                    if head["invalid_reason"] != "revoked":
                        _invalidate(tx, head, "revoked")
            for key_hash in sorted(present - known):
                tx.execute(
                    "INSERT INTO r3_withdrawals(tenant,task_id,scope_hash,event_hash) VALUES (?,?,?,?)",
                    *key,
                    key_hash,
                )
    # Redelivery of the same control after an explicit restoration is inert.
    # Changed payloads with the same event id still create a new tombstone
    # and fail immutable-event checks during whole-record validation.
    return arrived <= earlier and known <= present
