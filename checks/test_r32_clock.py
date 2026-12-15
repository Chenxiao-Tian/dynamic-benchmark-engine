"""Durable local scan. No provider response, external call or delivery needed."""

from __future__ import annotations

import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dbe import exam
from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES
from dbe.context_types import Demo, Requirements
from dbe.scenarios import _at
from dbe.shadow_clock import GoalChange, ShadowClock
from probes.r32_clock import run, timeline

KEY = b"k" * 32


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize(
    ("variant", "action", "reason"),
    [
        ("expired", "stop", "evidence_inactive"),
        ("revoke", "stop", "revoked"),
        ("update", "refresh", "dependency_changed"),
        ("noise", "skip", "unchanged"),
        ("switch", "replan", "goal_changed"),
    ],
)
def test_all_scenes_split_boundary(tmp_path, scene, variant, action, reason):
    start = fixture(Demo(scene=scene, variant="base")).task
    end = fixture(Demo(scene=scene, variant=variant)).task
    start.observations = end.observations
    changes = [GoalChange(at=end.at, brief=end.brief)] if variant == "switch" else []
    path = tmp_path / "clock"
    at = datetime.fromisoformat(end.at).astimezone(UTC)
    before = (at - timedelta(seconds=1)).isoformat()
    a = ShadowClock(path, KEY).scan("t", "x", start, until=before, changes=changes)
    assert [r.action for r in a.decisions] == ["start"]
    clock = ShadowClock(path, KEY)
    b = clock.scan("t", "x", start, until=at.isoformat(), changes=changes)
    assert [(r.action, r.reason) for r in b.decisions] == [(action, reason)]
    assert b.revision == (1 if variant == "noise" else 2)
    assert not b.dispatch_allowed and not b.decisions[0].dispatch_allowed
    start.observations.reverse()
    assert not clock.scan("t", "x", start, until=end.at, changes=changes).decisions
    whole = ShadowClock(tmp_path / "whole", KEY).scan(
        "t", "x", start, until=end.at, changes=changes
    )
    assert a.decisions + b.decisions == whole.decisions


def test_missed_window_no_lookahead_no_dispatch(tmp_path, monkeypatch):
    calls = []
    real = exam.freeze

    def check(step, **kwargs):
        assert all(row.available_at <= step.at for row in step.observations)
        calls.append(step.at)
        return real(step, **kwargs)

    def unexpected(*args, **kwargs):
        raise AssertionError("unexpected outbound call")

    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(exam, "freeze", check)
    task = timeline()
    clock = ShadowClock(tmp_path / "clock", KEY)
    clock.scan("t", "x", task, until=_at(21))
    assert calls == [_at(0), _at(20)]
    catchup = clock.scan("t", "x", task, until=_at(35))
    assert [d.action for d in catchup.decisions] == ["refresh", "refresh", "stop"]
    assert calls == [_at(i) for i in (0, 20, 22, 24, 32)]
    assert all(not x.dispatch_allowed for x in clock.history("t", task.principal, "x"))
    assert run()["repeat_decisions"] == 0


def test_failed_batch_retry_does_not_lose_earlier_boundary(tmp_path, monkeypatch):
    path = tmp_path / "clock"
    clock = ShadowClock(path, KEY)
    task = timeline()
    initial = clock.scan("t", "x", task, until=_at(21))
    real = exam.freeze

    def fail(step, **kwargs):
        if step.at == _at(24):
            raise RuntimeError("synthetic interruption")
        return real(step, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(exam, "freeze", fail)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            clock.scan("t", "x", task, until=_at(35))
    restarted = ShadowClock(path, KEY)
    assert restarted.history("t", task.principal, "x") == initial.decisions
    retry = restarted.scan("t", "x", task, until=_at(35))
    assert [d.at for d in retry.decisions] == [_at(22), _at(24), _at(32)]
    assert not restarted.scan("t", "x", task, until=_at(35)).decisions


def test_process_exit_between_two_sql_writes(tmp_path):
    path = tmp_path / "clock"
    task = timeline()
    first = ShadowClock(path, KEY).scan("t", "x", task, until=_at(21))
    child = """
import os, sys
from pathlib import Path
from dbe import exam
from dbe.shadow_clock import ShadowClock
from dbe.scenarios import _at
from probes.r32_clock import timeline
normal = exam.freeze
def interrupt(step, **kwargs):
    if step.at == _at(24):
        os._exit(73)
    return normal(step, **kwargs)
exam.freeze = interrupt
ShadowClock(Path(sys.argv[1]),b"k"*32).scan("t","x",timeline(),until=_at(35))
"""
    proc = subprocess.run(
        [sys.executable, "-c", child, str(path)],
        cwd=Path(__file__).resolve().parents[1],
        timeout=30,
        check=False,
    )
    assert proc.returncode == 73
    restarted = ShadowClock(path, KEY)
    assert restarted.history("t", task.principal, "x") == first.decisions
    assert [r.at for r in restarted.scan("t", "x", task, until=_at(35)).decisions] == [
        _at(22),
        _at(24),
        _at(32),
    ]


def test_backfill_rebuilds_without_losing_original_or_reusing_generation(tmp_path):
    clock = ShadowClock(tmp_path / "clock", KEY)
    task = timeline()
    correction = task.observations.pop(-2)
    first = clock.scan("t", "x", task, until=_at(35))
    assert [d.action for d in first.decisions] == ["start", "stop"]
    task.observations.extend([correction, correction])
    fixed = clock.scan("t", "x", task, until=_at(35))
    assert fixed.rebuilt and fixed.generation == 2
    assert [d.action for d in fixed.decisions] == [
        "start",
        "skip",
        "refresh",
        "refresh",
        "stop",
    ]
    assert clock.history("t", task.principal, "x") == fixed.decisions
    assert (
        clock.history("t", task.principal, "x", all_generations=True)
        == first.decisions + fixed.decisions
    )
    task.observations.pop()
    assert not clock.scan("t", "x", task, until=_at(36)).decisions
    task.observations.pop()
    with pytest.raises(ValueError):
        clock.scan("t", "x", task, until=_at(37))
    assert clock.history("t", task.principal, "x") == fixed.decisions


def test_competing_pollers_and_isolated_identities(tmp_path):
    path = tmp_path / "clock"
    task = timeline()
    clock = ShadowClock(path, KEY)

    def poll(_):
        return ShadowClock(path, KEY).scan("t", "x", task, until=_at(35))

    with ThreadPoolExecutor(max_workers=4) as pool:
        scans = list(pool.map(poll, range(8)))
    assert sorted(len(x.decisions) for x in scans) == [0] * 7 + [5]
    a = clock.history("t", task.principal, "x")
    b = clock.scan("different", "x", task, until=_at(35))
    c = clock.scan("t", "other", task, until=_at(35))
    task.principal = "another"
    for o in task.observations:
        o.access = ["another/calendar/meeting"]
    d = clock.scan("t", "x", task, until=_at(35))
    assert (
        len({x[0].fingerprint for x in (a, b.decisions, c.decisions, d.decisions)}) == 4
    )
    assert not clock.history("t", "absent", "x")


def test_same_second_and_goal_persistence(tmp_path):
    task = timeline()
    task.observations[-1].available_at = _at(32)
    goal = GoalChange(
        at=_at(22),
        requirements=Requirements(
            source="demo", confirmed_at=_at(22), required=["room"]
        ),
    )
    clock = ShadowClock(tmp_path / "clock", KEY)
    a = clock.scan("t", "x", task, until=_at(23), changes=[goal, goal])
    assert [(d.at, d.signal, d.action) for d in a.decisions][-1] == (
        _at(22),
        "goal",
        "replan",
    )
    b = clock.scan("t", "x", task, until=_at(35), changes=[goal])
    assert [d.action for d in b.decisions] == ["refresh", "stop"]
    other = GoalChange(at=_at(22), brief="请核对会议地点")
    with pytest.raises(ValueError):
        clock.scan("t", "x", task, until=_at(35), changes=[goal, other])
    with pytest.raises(ValueError):
        clock.scan("t", "x", task, until=_at(35))


def test_excludes_unrelated_evidence_and_raw_values(tmp_path):
    path = tmp_path / "clock"
    task = timeline()
    task.observations[-1].access = ["third/calendar/meeting"]
    task.observations[-2].entity = "foreign"
    clock = ShadowClock(path, KEY)
    a = clock.scan("private-tenant", "private-task", task, until=_at(35))
    assert len(a.decisions) == 1
    raw = path.read_bytes() + repr(a).encode()
    for text in (
        "private-tenant",
        "private-task",
        task.principal,
        task.brief,
        task.observations[0].text,
        "会议室",
        "delivery-20",
    ):
        assert text.encode() not in raw
    assert KEY not in raw
    with pytest.raises(ValueError):
        ShadowClock(path, b"z" * 32)
    with pytest.raises(ValueError):
        clock.scan("private-tenant", "private-task", task, until=_at(34))
    task.count = 1
    with pytest.raises(ValueError):
        clock.scan("private-tenant", "private-task", task, until=_at(35))


def test_same_second_revocation_wins_and_cannot_be_released(tmp_path):
    task = timeline()
    revocation = task.observations[-1]
    revocation.available_at = revocation.valid_from = revocation.observed_at = (
        revocation.occurred_at
    ) = _at(22)
    goal = GoalChange(at=_at(22), brief="请核对会议地点")
    clock = ShadowClock(tmp_path / "clock", KEY)
    answer = clock.scan("t", "x", task, until=_at(22), changes=[goal])
    final = answer.decisions[-1]
    assert len(answer.decisions) == 3
    assert (final.signal, final.action, final.reason, final.dispatch_allowed) == (
        "goal",
        "stop",
        "revoked",
        False,
    )


def test_known_timer_hints_do_not_expose_future_events(tmp_path):
    clock = ShadowClock(tmp_path / "clock", KEY)
    task = timeline()
    assert clock.scan("t", "x", task, until=_at(19)).next_boundary is None
    assert clock.scan("t", "x", task, until=_at(20)).next_boundary == _at(22)
    assert clock.scan("t", "x", task, until=_at(22)).next_boundary == _at(24)
    assert clock.scan("t", "x", task, until=_at(24)).next_boundary is None
    first, _, on, off = clock.history("t", task.principal, "x")
    assert first.rubric_fingerprint == on.rubric_fingerprint == off.rubric_fingerprint
    assert len({first.fingerprint, on.fingerprint, off.fingerprint}) == 3
    assert first.proposed >= first.distinct_eligible >= 1
    assert first.margin is not None
    goal = GoalChange(
        at=_at(25), brief="请确认主持人、会议方式和议程，最好带上会议时长。"
    )
    changed = clock.scan("t", "x", task, until=_at(25), changes=[goal]).decisions[0]
    assert (
        changed.rubric_fingerprint
        and changed.rubric_fingerprint != first.rubric_fingerprint
    )


def test_reject_unrelated_database(tmp_path):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "store.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE unrelated (name TEXT)")
    with pytest.raises(ValueError, match="separate"):
        ShadowClock(path, KEY)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [
            ("unrelated",)
        ]


def test_login_without_goal_then_confirmation_and_policy_denial(tmp_path):
    clock = ShadowClock(tmp_path / "clock", KEY)
    task = timeline()
    task.brief = ""
    task.signal = "login"
    goal = GoalChange(
        at=_at(2),
        requirements=Requirements(
            source="reviewer", confirmed_at=_at(2), required=["room"]
        ),
    )
    seen = clock.scan(
        "t",
        "x",
        task,
        until=_at(2),
        changes=[goal],
        policy={
            "scene": "meeting",
            "purpose": "meeting",
            "allowed": ["topic"],
            "version": "v1",
        },
    )
    start, confirmed = seen.decisions
    assert (start.action, start.reason) == ("clarify", "missing_goal")
    assert (confirmed.action, confirmed.status, confirmed.exam_reason) == (
        "replan",
        "abstain",
        "policy_denied",
    )
    assert not confirmed.rubric_fingerprint and not confirmed.dispatch_allowed
