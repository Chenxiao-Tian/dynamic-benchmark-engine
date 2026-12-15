"""Reproduce a synthetic missed interval, a restart and a delayed revocation."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from dbe.context_demo import fixture
from dbe.context_types import Demo, Task
from dbe.scenarios import _at
from dbe.shadow_clock import ShadowClock


def timeline() -> Task:
    """A meeting moves for two minutes. The permission is revoked later."""
    task = fixture(Demo(scene="meeting", variant="base")).task
    task.at = _at(0)
    for row in task.observations:
        row.available_at = row.valid_from = row.observed_at = row.occurred_at = _at(0)
    for minute, kind, text in [
        (20, "message", "更正 room=会议室 B"),
        (32, "permission", "撤销授权 room"),
    ]:
        task.observations.append(
            task.observations[0].model_copy(
                update=dict(
                    id=f"delivery-{minute}",
                    event_id=f"event-{minute}",
                    revision=minute,
                    kind=kind,
                    text=text,
                    occurred_at=_at(minute),
                    observed_at=_at(minute),
                    available_at=_at(minute),
                    valid_from=_at(22 if minute == 20 else 32),
                    valid_to=_at(24) if minute == 20 else None,
                )
            )
        )
    return Task.model_validate(task.model_dump())


def run() -> dict:
    task = timeline()
    delayed = task.observations.pop()
    with TemporaryDirectory() as directory:
        path = Path(directory) / "clock.sqlite"
        # Reproducible synthetic run only, never reuse this public demonstration key.
        key = b"public-fixture-clock-only".ljust(32, b".")
        clock = ShadowClock(path, key)
        first = clock.scan("demo", "case", task, until=_at(21))
        resumed = ShadowClock(path, key)
        catchup = resumed.scan("demo", "case", task, until=_at(35))
        task.observations.append(delayed)
        revised = resumed.scan("demo", "case", task, until=_at(35))
        retry = resumed.scan("demo", "case", task, until=_at(35))
        history = resumed.history("demo", task.principal, "case")
        if (
            [d.action for d in history]
            != ["start", "skip", "refresh", "refresh", "stop"]
            or [d.at for d in catchup.decisions] != [_at(22), _at(24)]
            or not revised.rebuilt
            or history[-1].reason != "revoked"
            or retry.decisions
            or any(d.dispatch_allowed for d in history)
        ):
            raise RuntimeError("unexpected synthetic timeline")
        return dict(
            mode="synthetic_audit_only",
            dispatch_allowed=False,
            before_restart=first.through,
            missed_instants=[d.at for d in catchup.decisions],
            corrected_generation=revised.generation,
            repeat_decisions=len(retry.decisions),
            through=retry.through,
            corrected_history=[asdict(d) for d in history],
        )


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
