"""Bounded poll captured after a temporary dependency had already reverted."""

from datetime import datetime, timedelta
from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_types import Demo, Task
from dbe.models import Observation
from dbe.r3_contract import Goal
from dbe.task_trigger import decide


def tick(task: Task, seconds: int) -> str:
    assert task.previous_at
    return (
        datetime.fromisoformat(task.previous_at) + timedelta(seconds=seconds)
    ).isoformat()


def task_with(text: str, **overrides: Any) -> Task:
    task = fixture(Demo(variant="noise")).task
    start = tick(task, 20)
    event = dict(
        task.observations[0].model_dump(),
        id="temp",
        event_id="temp",
        text=text,
        revision=8,
        kind="permission" if "授权" in text else "fact",
        occurred_at=start,
        observed_at=start,
        available_at=start,
        valid_from=tick(task, 80),
        valid_to=tick(task, 120),
    )
    task.observations.append(Observation.model_validate({**event, **overrides}))
    return task


def run(task: Task) -> dict[str, Any]:
    goal = Goal(required=["place"])
    return decide(task, goal, goal, goal, goal)


@pytest.mark.parametrize("text", ["更正 place=酒店", "更正 place=家", "撤回 place"])
def test_same_endpoints_still_invalidate_old_decision(text: str) -> None:
    task = task_with(text)
    result = run(task)
    assert result["action"] == "refresh" and result["invalidate"]
    assert result["changed"] == ["place"]
    assert [row["at"] for row in result["window_changes"]] == [
        tick(task, 80),
        tick(task, 120),
    ]
    assert "酒店" not in str(result) and "temp" not in str(result)
    task.observations.reverse()
    assert run(task) == result


def test_revoke_and_expire_inside_window_prevents_silent_reuse() -> None:
    task = task_with("撤销授权 place")
    result = run(task)
    assert result["action"] == "stop" and result["reason"] == "revoked"
    assert result["invalidate"] and not result["emit"]
    assert result["window_changes"][0]["reason"] == "revoked"
    resumed = task.model_copy(update={"previous_at": tick(task, 100)})
    assert run(resumed)["action"] == "refresh"


NEGATIVE_EVENTS: list[tuple[str, dict[str, Any]]] = [
    ("更正 place=酒店", {"revision": 0, "source": "业务服务", "actor": "service"}),
    ("撤销授权 place", {"actor": "service"}),
    ("撤销授权 place", {"access": ["someone/fitness/workout"]}),
    ("更正 place=酒店", {"entity": "other"}),
    ("更正 minutes=15", {}),
    ("建议 place=酒店", {}),
]


@pytest.mark.parametrize(("text", "updates"), NEGATIVE_EVENTS)
def test_other_sources_and_unrelated_fields_do_not_reopen_work(
    text: str, updates: dict[str, Any]
) -> None:
    result = run(task_with(text, **updates))
    assert result["action"] == "skip" and not result["window_changes"]


def test_stale_before_arrival_or_effective_only_later_remains_inactive() -> None:
    task = task_with("更正 place=宿舍")
    expired = task_with("更正 place=宿舍", available_at=tick(task, 120))
    assert run(expired)["action"] == "skip"
    future = task_with(
        "更正 place=宿舍", valid_from=tick(task, 241), valid_to=tick(task, 300)
    )
    assert run(future)["action"] == "skip"


def test_late_valid_correction_and_duplicate_start_at_knowledge_time() -> None:
    task = task_with("更正 place=宿舍")
    late = task_with("更正 place=宿舍", available_at=tick(task, 95))
    late.observations.append(
        late.observations[-1].model_copy(
            update={"id": "dup2", "available_at": tick(task, 112)}
        )
    )
    assert [r["at"] for r in run(late)["window_changes"]] == [
        tick(task, 95),
        tick(task, 120),
    ]


def test_same_second_revision_tie_and_half_open_end() -> None:
    task = task_with("撤销授权 place")
    event = task.observations[-1].model_copy(
        update={
            "id": "restored",
            "event_id": "restored",
            "text": "恢复授权 place",
            "revision": 9,
        }
    )
    task.observations.append(event)
    assert run(task)["action"] == "skip"
    task.observations.pop()
    task.at = tick(task, 120)
    assert run(task)["action"] == "stop"
    task.at = tick(task, 80)
    assert run(task)["action"] == "stop"
    task.at = tick(task, 79)
    assert run(task)["action"] == "skip"


def replay_actions() -> dict[str, Any]:
    """Stable action-only cohort, runnable against source trees predating R3.2."""
    import runpy
    from pathlib import Path
    from time import perf_counter_ns

    from dbe.goal_interpreter import interpret

    semantics = runpy.run_path(
        str(Path(__file__).with_name("test_r32_trigger_semantics.py"))
    )
    rows = []

    def record(group: str, expected: str, result: dict[str, Any], start: int) -> None:
        rows.append(
            dict(
                group=group,
                expected=expected,
                actual=result["action"],
                reason=result["reason"],
                elapsed_ns=perf_counter_ns() - start,
            )
        )

    for scene, old, new, expected in semantics["SEMANTIC_PAIRS"]:
        start = perf_counter_ns()
        prior = interpret(semantics["sample"](scene, old))
        task = fixture(Demo(scene=scene, variant="switch", brief=new)).task
        task.previous_brief = old
        goal = interpret(task)
        held = Goal(required=goal.required)
        record(scene, expected, decide(task, goal, held, prior, held), start)
    for text, expected in [
        ("更正 place=酒店", "refresh"),
        ("更正 place=家", "refresh"),
        ("撤回 place", "refresh"),
        ("撤销授权 place", "stop"),
    ]:
        start = perf_counter_ns()
        record("window", expected, run(task_with(text)), start)
    for text, overrides in NEGATIVE_EVENTS:
        start = perf_counter_ns()
        record("negative", "skip", run(task_with(text, **overrides)), start)
    return dict(
        protocol="r32-trigger-actions/1",
        synthetic=True,
        second_reader="fixed_stub",
        count=len(rows),
        correct=sum(x["actual"] == x["expected"] for x in rows),
        missed=sum(
            x["actual"] in {"skip", "clarify"} and x["expected"] != "skip" for x in rows
        ),
        false_positive=sum(
            x["actual"] != "skip" and x["expected"] == "skip" for x in rows
        ),
        rows=rows,
    )


if __name__ == "__main__":
    import json

    print(json.dumps(replay_actions(), indent=2))
