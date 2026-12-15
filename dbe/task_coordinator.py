"""R3.1 synchronous ingress for a single authenticated task stream.

The caller supplies a durable watermark (previous_at), a clock, and a handler
which commits the decision and watermark under the store's tenant/task CAS.
A failed CAS must raise, then reload and replay from the committed watermark.
One second is an atomic logical instant. A late poll visits each missed instant
in order for audit. It cannot authorize sending a historical decision.
"""

from collections.abc import Callable, Iterable
from typing import Any, Literal

from .context_types import Task
from .models import Observation, local_time

Signal = Literal["event", "timer"]


def revision_pair(previous: int, decision: dict[str, Any]) -> tuple[int, int]:
    """Only a certified no-op can preserve an outstanding version."""
    action = decision["action"]
    if previous < 0 or action not in {
        "start",
        "replan",
        "refresh",
        "stop",
        "clarify",
        "skip",
    }:
        raise ValueError("invalid transition")
    return previous, previous + int(action != "skip")


def changes_due(
    records: Iterable[Observation], entity: str, audience: str, after: str, until: str
) -> list[tuple[str, Signal]]:
    """Select visible deliveries and half-open boundaries in (after, until]."""
    lower, upper = local_time(after), local_time(until)
    schedule: dict[str, Signal] = {}
    for row in records:
        if (
            row.entity != entity
            or audience not in row.access
            or row.available_at > upper
        ):
            continue
        if lower < row.available_at:
            schedule[row.available_at] = "event"
        for bound in (row.valid_from, row.valid_to):
            if bound and max(lower, row.available_at) < bound <= upper:
                schedule.setdefault(bound, "timer")
    return sorted(schedule.items())


def coordinate(
    task: Task, clock: Callable[[], str], dispatch: Callable[[Task], None]
) -> None:
    """Drain a bounded timeline using an injected clock, without sleeping.

    This handles observations and timers for an already confirmed goal. Login,
    start and goal instructions enter decide directly. A handler failure aborts
    immediately so no later checkpoint can leapfrog an uncommitted decision.
    """
    after = task.previous_at
    if not after or task.signal not in {"timer", "event"}:
        raise ValueError("event or timer replay requires a watermark")
    view = "/".join((task.principal, task.recipient, task.purpose))
    rows = [
        r for r in task.observations if r.entity == task.entity and view in r.access
    ]
    for at, signal in changes_due(rows, task.entity, view, after, clock()):
        step = Task.model_validate(
            {
                **task.model_dump(exclude={"observations"}),
                "signal": signal,
                "at": at,
                "previous_at": after,
                "observations": [
                    o.model_copy(deep=True) for o in rows if o.available_at <= at
                ],
            }
        )
        dispatch(step)
        after = at
