"""Atomic multi-task scheduling over the existing synthetic clock."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest

from dbe import exam
from dbe.context_types import Task
from dbe.scenarios import _at
from dbe.shadow_clock import GoalChange, ShadowClock
from dbe.shadow_runner import ShadowRunner
from probes.r32_clock import timeline
from probes.r33_clock import run

KEY = b"K" * 32


def test_probe_and_restart() -> None:
    r = run()
    assert r["late_generation"] == 2 and not r["dispatch_allowed"]
    assert r["registered"] == 3 and r["external_calls"] == 0


def test_due_selection_no_lookahead_and_goals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = ShadowRunner(tmp_path / "clock", KEY)
    task = timeline()
    goal = GoalChange(at=_at(10), brief="请核对会议地点")
    calls = []
    original = exam.freeze

    def check(step: Task, **kwargs: Any) -> Any:
        assert all(row.available_at <= step.at for row in step.observations)
        calls.append(step.at)
        return original(step, **kwargs)

    monkeypatch.setattr(exam, "freeze", check)
    runner.submit("a", "t", task, changes=[goal])
    assert not runner.tick("a", _at(-1))
    assert runner.next_due("a") == _at(0)
    result = runner.tick("a", _at(5))[0]
    assert result.scan and result.scan.next_boundary is None
    assert runner.next_due("a") == _at(10)
    assert not runner.tick("a", _at(9))
    assert calls == [_at(0)]
    changed = runner.tick("a", _at(10))[0].scan
    assert changed and changed.decisions[0].signal == "goal"
    assert runner.next_due("a") == _at(20)
    runner.tick("a", _at(21))
    assert runner.next_due("a") == _at(22)
    runner.tick("a", _at(35))
    assert calls == [_at(i) for i in (0, 10, 20, 22, 24, 32)]
    assert not runner.tick("a", _at(30))
    assert not runner.tick("a", _at(35))


def test_failed_task_does_not_starve_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "clock"
    runner = ShadowRunner(path, KEY)
    task = timeline()
    runner.submit("a", "broken", task)
    other = timeline()
    other.observations = other.observations[:-2]
    runner.submit("a", "healthy", other)
    original = exam.freeze

    def fail(step: Task, **kwargs: Any) -> Any:
        if step.at == _at(24):
            raise OSError("simulated interruption")
        return original(step, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(exam, "freeze", fail)
        result = runner.tick("a", _at(35))
    assert len(result) == 2 and sorted(r.failures for r in result) == [0, 1]
    assert not runner.clock.history("a", task.principal, "broken")
    assert len(runner.clock.history("a", task.principal, "healthy")) == 1
    assert runner.stats("a")["retrying"] == 1
    assert not runner.tick("a", _at(35))
    resumed = ShadowRunner(path, KEY)
    replay = resumed.tick("a", _at(36))[0]
    assert replay.scan and len(replay.scan.decisions) == 5
    assert resumed.stats("a") == dict(registered=2, scheduled=0, retrying=0)


def test_process_interrupted_after_ledger_before_queue_commit(tmp_path: Path) -> None:
    path = tmp_path / "clock"
    runner = ShadowRunner(path, KEY)
    task = timeline()
    runner.submit("t", "id", task)
    runner.tick("t", _at(21))
    script = """
import os, sys
from pathlib import Path
from dbe.shadow_runner import ShadowRunner,_Ledger
from dbe.scenarios import _at
_Ledger.next_due=lambda *args:os._exit(71)
ShadowRunner(Path(sys.argv[1]),b'K'*32).tick('t',_at(35))
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        timeout=20,
        check=False,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert child.returncode == 71
    fresh = ShadowRunner(path, KEY)
    assert fresh.next_due("t") == _at(22)
    assert len(fresh.clock.history("t", task.principal, "id")) == 2
    scan = fresh.tick("t", _at(35))[0].scan
    assert scan and [d.at for d in scan.decisions] == [_at(i) for i in (22, 24, 32)]
    assert not fresh.tick("t", _at(35))


def test_competition_and_isolation(tmp_path: Path) -> None:
    path = tmp_path / "clock"
    runner = ShadowRunner(path, KEY)
    task = timeline()
    for i in range(4):
        runner.submit("one", f"k{i}", task)
    runner.submit("two", "k0", task)
    assert len(runner.tick("one", _at(35), limit=1)) == 1

    def compete(_: int) -> int:
        return len(ShadowRunner(path, KEY).tick("one", _at(35)))

    with ThreadPoolExecutor(max_workers=4) as workers:
        assert sum(workers.map(compete, range(8))) == 3
    assert (
        runner.stats("one")["scheduled"] == 0 and runner.stats("two")["scheduled"] == 1
    )
    assert not runner.clock.history("two", task.principal, "k0")
    assert len(runner.tick("two", _at(35))) == 1
    assert runner.clock.history("two", task.principal, "k0") != runner.clock.history(
        "one", task.principal, "k0"
    )
    assert runner.next_due("absent") is None


def test_snapshot_integrity_duplicate_policy_and_legacy_ownership(
    tmp_path: Path,
) -> None:
    path = tmp_path / "clock"
    task = timeline()
    legacy = ShadowClock(path, KEY)
    legacy.scan("a", "direct", task, until=_at(20))
    runner = ShadowRunner(path, KEY)
    with pytest.raises(ValueError, match="cannot be adopted"):
        runner.submit("a", "direct", task)
    assert runner.submit("a", "queued", task)
    with pytest.raises(ValueError, match="scheduled stream"):
        legacy.scan("a", "queued", task, until=_at(20))
    duplicate = task.model_copy(deep=True)
    duplicate.observations.append(duplicate.observations[0].model_copy(deep=True))
    duplicate.observations.reverse()
    assert not runner.submit("a", "queued", duplicate)
    duplicate.observations[0].text = "different"
    with pytest.raises(ValueError, match="conflicting"):
        runner.submit("a", "queued", duplicate)
    with pytest.raises(ValueError, match="configuration"):
        runner.submit("a", "queued", task, policy={"version": "changed"})
    task.observations.pop()
    with pytest.raises(ValueError, match="removal"):
        runner.submit("a", "queued", task)
    assert runner.next_due("a") == _at(0)


def test_sealed_history_and_failed_open(tmp_path: Path) -> None:
    path = tmp_path / "clock"
    runner = ShadowRunner(path, KEY)
    task = timeline()
    runner.submit("private-domain", "private-job", task)
    raw = path.read_bytes()
    for secret in [
        "private-domain",
        "private-job",
        task.brief,
        task.principal,
        task.observations[0].text,
    ]:
        assert secret.encode() not in raw
    with pytest.raises(ValueError):
        ShadowRunner(path, b"d" * 32)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE shadow_schedule SET envelope=zeroblob(100)")
    failed = runner.tick("private-domain", _at(35))[0]
    assert failed.failures == 1 and failed.scan is None
    assert not runner.clock.history("private-domain", task.principal, "private-job")


def test_worker_wakes_for_new_registration_and_stops(tmp_path: Path) -> None:
    runner = ShadowRunner(tmp_path / "clock", KEY)
    task = timeline()
    stop = Event()
    ready = Event()

    def clock() -> str:
        ready.set()
        return _at(35)

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(runner.serve, "a", stop, now=clock, heartbeat=0.05)
        try:
            assert ready.wait(2)
            runner.submit("a", "auto", task)
            deadline = monotonic() + 4
            while runner.stats("a")["scheduled"] and monotonic() < deadline:
                sleep(0.01)
            assert len(runner.clock.history("a", task.principal, "auto")) == 5
        finally:
            stop.set()
            worker.result(timeout=3)
