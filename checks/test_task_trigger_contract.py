"""Executable R3.1 decision table. All clocks and inputs are synthetic."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES
from dbe.context_types import Demo, Task
from dbe.models import Observation
from dbe.r3_contract import Goal
from dbe.scenarios import _at, dinner
from dbe.task_coordinator import changes_due, coordinate, revision_pair
from dbe.task_trigger import decide


def sample(**updates: Any) -> Task:
    data = fixture(Demo(variant="noise")).task.model_dump()
    return Task.model_validate({**data, **updates})


def shifted(at: str, count: int) -> str:
    return (datetime.fromisoformat(at) + timedelta(seconds=count)).isoformat()


def check(task: Task, key: str = "minutes") -> dict[str, Any]:
    goal = Goal(required=[key])
    return decide(task, goal, goal, goal, goal)


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize(
    ("variant", "action"),
    [
        ("base", "start"),
        ("update", "refresh"),
        ("switch", "replan"),
        ("revoke", "stop"),
        ("expired", "stop"),
        ("noise", "skip"),
    ],
)
def test_table(scene: Any, variant: Any, action: str) -> None:
    task = fixture(Demo(scene=scene, variant=variant)).task
    a, b, *_ = PROFILES[scene].labels
    old = Goal(required=[a])
    new = Goal(required=[b]) if variant == "switch" else old
    decision = decide(task, new, new, old, old)
    assert decision["action"] == action
    assert decision["emit"] == (action in {"start", "refresh", "replan"})
    assert revision_pair(5, decision) == (5, 5 if action == "skip" else 6)


def test_activity_and_instruction_changes() -> None:
    before = Goal(activity="strength", required=["place"])
    changed = Goal(activity="mobility", required=["place"])
    task = sample(
        signal="goal", previous_brief="请在家安排力量训练", brief="请在家安排拉伸训练"
    )
    assert decide(task, changed, changed, before, before)["action"] == "replan"
    equivalent = before.model_copy(update={"reasons": {"place": "居家"}})
    assert (
        decide(
            sample(signal="goal", brief="居家力量训练"),
            equivalent,
            before,
            before,
            before,
        )["action"]
        == "skip"
    )
    for goal in [
        Goal(required=["place"], activity="strength", forbidden=["equipment"]),
        Goal(required=["place"], activity="strength", optional=["equipment"]),
        Goal(required=["place"], activity="strength", expected={"place": "家"}),
    ]:
        assert decide(task, goal, goal, before, before)["action"] == "replan"
    assert (
        decide(task, changed, Goal(unclear=["place"]), before, before)["action"]
        == "clarify"
    )
    assert (
        check(sample(signal="login", brief="", previous_at=None, previous_brief=None))[
            "action"
        ]
        == "clarify"
    )


def test_late_correction_and_same_value_new_proof() -> None:
    task = sample()
    first = task.observations[0]
    for phrase in ["更正 minutes=20", first.text]:
        late = first.model_copy(
            update={
                "id": "new",
                "text": phrase,
                "event_id": "new",
                "available_at": task.at,
                "revision": 99,
            }
        )
        rows = [late, first]
        decision = check(sample(observations=rows))
        assert decision["action"] == "refresh"
        assert decision["changed"] == ["minutes"]
        assert check(sample(observations=rows[::-1])) == decision
        assert (
            check(sample(observations=rows, at=shifted(task.at, -1)))["action"]
            == "skip"
        )
        assert (
            check(
                sample(observations=[first, late.model_copy(update={"revision": 0})])
            )["action"]
            == "skip"
        )


def test_identity_collision_source_conflict_and_scope() -> None:
    task = sample()
    old = task.observations[0]
    bad = old.model_copy(
        update={"text": "更正 minutes=10", "id": "bad", "available_at": task.at}
    )
    assert check(sample(observations=[old, bad]))["action"] == "clarify"
    tied = bad.model_copy(update={"event_id": "new", "source": "another"})
    assert check(sample(observations=[old, tied]))["action"] == "clarify"
    changes: list[dict[str, Any]] = [
        {"access": ["demo02/fitness/workout"]},
        {"entity": "foreign"},
    ]
    for change in changes:
        assert (
            check(sample(observations=[old, tied.model_copy(update=change)]))["action"]
            == "skip"
        )


def test_revocation_precedes_ambiguity_and_replay() -> None:
    task = fixture(Demo(variant="revoke")).task
    prior = Goal(required=["minutes"])
    assert decide(task, Goal(), Goal(), prior, prior)["action"] == "stop"
    duplicate = task.observations[0].model_copy(
        update={"id": "repeat", "available_at": shifted(task.at, 1)}
    )
    assert (
        check(
            sample(observations=[*task.observations, duplicate], at=shifted(task.at, 1))
        )["action"]
        == "stop"
    )


def test_injected_timer_late_poll_and_restart() -> None:
    task = fixture(Demo(variant="expired")).task
    instant = datetime.fromisoformat(task.at).astimezone(UTC).isoformat()
    assert (
        check(sample(observations=task.observations, at=shifted(instant, -1)))["action"]
        == "skip"
    )
    for second in [0, 1]:
        assert (
            check(sample(observations=task.observations, at=shifted(instant, second)))[
                "action"
            ]
            == "stop"
        )
    seen: list[str] = []

    def dispatch(step: Task) -> None:
        seen.append(check(step)["action"])

    coordinate(task, lambda: shifted(instant, -1), dispatch)
    assert seen == []
    coordinate(task, lambda: shifted(instant, 1), dispatch)
    assert seen == ["stop"]
    resumed = sample(
        previous_at=task.at, at=shifted(instant, 1), observations=task.observations
    )
    coordinate(resumed, lambda: shifted(instant, 1), dispatch)
    assert seen == ["stop"]


def test_dinner_short_window_not_coalesced() -> None:
    data = dinner(transient=True)
    rows = [
        Observation.model_validate({**o, "access": ["user/self/planning"]})
        for o in data["observations"]
    ]
    observed = changes_due(rows, "dinner", "user/self/planning", _at(20), _at(24))
    assert observed == [(_at(22), "event"), (_at(24), "event")]


def test_replay_fail_fast_and_short_correction() -> None:
    task = sample()
    first = task.observations[0]
    rows = [first]
    for second in (60, 180):
        tick = shifted(task.previous_at or task.at, second)
        rows.append(
            first.model_copy(
                update={
                    "id": f"x{second}",
                    "event_id": f"x{second}",
                    "revision": second,
                    "text": f"更正 minutes={second}",
                    "available_at": tick,
                    "observed_at": tick,
                    "occurred_at": tick,
                    "valid_from": tick,
                }
            )
        )
    task = sample(observations=rows[::-1])
    seen: list[tuple[str, str]] = []

    def handler(step: Task) -> None:
        assert all(o.available_at <= step.at for o in step.observations)
        seen.append((step.at, check(step)["action"]))

    def abort(step: Task) -> None:
        handler(step)
        raise RuntimeError("stale revision")

    with pytest.raises(RuntimeError):
        coordinate(task, lambda: task.at, abort)
    assert len(seen) == 1
    seen.clear()
    coordinate(task, lambda: task.at, handler)
    assert seen == [(o.available_at, "refresh") for o in rows[1:]]
