"""Threaded local SQLite exercise. Run python -m probes.pilot_load --out NEW.json.

There is no supplied database, network destination or production configuration.
Workers share one temporary SQLite WAL file. Each task owns one event and one
replay after completion. Distinct tasks overlap, duplicate attempts are serial
within a task. The receiver records a synthetic effect, not an external action.
"""

import argparse
import json
import os
import platform
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, get_ident
from time import perf_counter_ns
from typing import Any

from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_profiles import SceneName
from dbe.context_receipts import dispatch_local, enqueue_local
from dbe.context_store import ContextStore
from dbe.context_types import Demo, Variant
from dbe.r3_contract import VERSION
from dbe.store import Store, required

Row = dict[str, Any]
_SCENES: tuple[SceneName, ...] = ("breakfast", "ride", "fitness", "shopping", "meeting")
_VARIANTS: tuple[Variant, ...] = ("base", "update", "switch")
_WORKERS = 4
_ROUNDS = 7
_ACTIONS = {"base": "start", "update": "refresh", "switch": "replan"}


def _sample(db: ContextStore, job: tuple[int, SceneName, Variant]) -> Row:
    index, scene, variant = job
    task_id = f"independent-{index}"
    event_id = f"event-{index}"
    row: Row = dict(scene=scene, variant=variant, thread=get_ident(), error=None)
    phase = "fixture"
    try:
        request = fixture(Demo(scene=scene, variant=variant))
        submit = partial(
            run,
            request,
            storage=db,
            tenant=db.tenant_id,
            task_id=task_id,
            event_id=event_id,
        )
        phase = "run"
        started = perf_counter_ns()
        outcome = submit()
        prepared = perf_counter_ns()
        permit = outcome.permit
        if (
            permit is None
            or outcome.internal["status"] != "ready"
            or outcome.internal["trigger"]["action"] != _ACTIONS[variant]
            or permit.binding.task_id != task_id
            or permit.binding.revision != 1
        ):
            row["error"] = "not_ready"
            return row

        phase = "queue"
        delivery = enqueue_local(db, permit, request.recheck_at, request.updates)
        queued = perf_counter_ns()
        phase = "dispatch"
        first = dispatch_local(
            db, permit, delivery, request.recheck_at, request.updates
        )
        sent = perf_counter_ns()
        if first["status"] != "succeeded" or first["attempts"] != 1:
            row["error"] = "first_dispatch"
            return row

        phase = "duplicate"
        replay = submit()
        if (
            replay.internal["status"] != "unchanged"
            or replay.internal["reason"] != "same_event"
            or replay.internal["revision"] != 1
            or replay.permit is not None
        ):
            row["error"] = "event_not_deduplicated"
            return row
        same = enqueue_local(db, permit, request.recheck_at, request.updates)
        if same != delivery:
            row["error"] = "queue_not_deduplicated"
            return row
        duplicate = dispatch_local(
            db, permit, same, request.recheck_at, request.updates
        )
        ended = perf_counter_ns()
        if duplicate != first or not db.local_received(delivery):
            row["error"] = "duplicate_dispatch"
            return row
        row["ns"] = dict(
            run=prepared - started,
            queue=queued - prepared,
            dispatch=sent - queued,
            first=sent - started,
            replay=ended - sent,
            total=ended - started,
        )
    except Exception as exc:
        row["error"] = phase + "." + type(exc).__name__
    return row


def _effects(db: ContextStore) -> dict[str, int]:
    """Read persisted facts independently of the worker return values."""
    with db.db.transaction(db.tenant_id) as tx:
        return required(
            tx.one("""
            SELECT
              (SELECT count(*) FROM r3_tasks) AS revisions,
              (SELECT count(DISTINCT task_id) FROM r3_tasks) AS distinct_tasks,
              (SELECT count(*) FROM r3_outbox) AS deliveries,
              (SELECT count(*) FROM r3_outbox WHERE status='succeeded' AND attempts=1 AND invalidated=0) AS single_successes,
              (SELECT count(*) FROM r3_local) AS receiver_effects,
              (SELECT count(*) FROM r3_receipts WHERE status='received') AS received,
              (SELECT count(*) FROM r3_receipts WHERE status='succeeded') AS succeeded,
              (SELECT count(*) FROM r3_receipts WHERE status NOT IN ('succeeded','received')) AS other_receipts,
              (SELECT count(*) FROM r3_events WHERE stage='E' AND status='dispatched') AS dispatches,
              (SELECT count(*) FROM r3_outbox o JOIN r3_local l USING(tenant,delivery_id)
                WHERE (SELECT count(*) FROM r3_receipts r WHERE r.tenant=o.tenant AND r.delivery_id=o.delivery_id AND r.status='received')=1
                  AND (SELECT count(*) FROM r3_receipts r WHERE r.tenant=o.tenant AND r.delivery_id=o.delivery_id AND r.status='succeeded')=1) AS reconciled
        """)
        )


def _percentiles(values: list[int]) -> dict[str, float]:
    ordered = sorted(values)
    if not ordered:
        return {}
    return {
        f"p{p}": round(ordered[ceil(len(values) * p / 100) - 1] / 1_000_000, 3)
        for p in (50, 95, 99)
    }


def exercise() -> Row:
    jobs = [
        (i, scene, variant)
        for i, (scene, variant) in enumerate(
            [(s, v) for s in _SCENES for v in _VARIANTS] * _ROUNDS
        )
    ]
    with TemporaryDirectory(prefix="r3-synthetic-") as scratch:
        store = Store(str(Path(scratch) / "load.sqlite"))
        store.migrate()
        db = ContextStore(store, "isolated")
        barrier = Barrier(_WORKERS, timeout=5)
        start = perf_counter_ns()
        with ThreadPoolExecutor(
            max_workers=_WORKERS, initializer=barrier.wait
        ) as executor:
            rows = list(executor.map(partial(_sample, db), jobs))
        wall_ns = perf_counter_ns() - start
        effects = _effects(db)
    completed = [r for r in rows if not r["error"]]
    workers = len({r["thread"] for r in rows})
    failures = Counter(r["error"] for r in rows if r["error"])
    mismatches = [
        key
        for key, count in effects.items()
        if count != (0 if key == "other_receipts" else len(jobs))
    ]
    return dict(
        version=VERSION,
        synthetic=True,
        scope="临时 SQLite WAL，单租户合成任务与本地模拟接收方。无网络调用，未测线上服务。",
        workload="独立任务并行。每个任务先决策、入队、派发，再串行重放同一事件、入队和派发。每个任务只应产生一次本地接收和两条回执。",
        timing="每项延迟按成功任务取最近秩分位数。first 从 run 到首次收妥回执，total 另含重复请求。wall_ms 含线程启动与样例构造，排除迁移和事后审计。",
        environment=dict(
            python=platform.python_version(),
            platform=platform.system(),
            machine=platform.machine(),
            sqlite=sqlite3.sqlite_version,
            logical_cpus=os.cpu_count(),
            threads_configured=_WORKERS,
            threads_observed=workers,
        ),
        tasks=len(jobs),
        completed=len(completed),
        failures=len(rows) - len(completed),
        errors=dict(failures),
        coverage={
            f"{s}/{v}": sum(r["scene"] == s and r["variant"] == v for r in completed)
            for s in _SCENES
            for v in _VARIANTS
        },
        wall_ms=round(wall_ns / 1_000_000, 3),
        latency_ms={
            k: _percentiles([r["ns"][k] for r in completed])
            for k in ("run", "queue", "dispatch", "first", "replay", "total")
        },
        effects=effects,
        unexpected_counts=mismatches,
        ok=not failures
        and not mismatches
        and len(completed) == len(jobs) >= 100
        and workers == _WORKERS,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    out = parser.parse_args().out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as handle:
        result = exercise()
        json.dump(result, handle, sort_keys=True, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(
        json.dumps(
            {
                key: result[key]
                for key in ("ok", "tasks", "completed", "failures", "wall_ms")
            }
        )
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
