"""Exercise abrupt worker exits, with independent loopback HTTP receipts."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import secrets
import threading
from concurrent.futures import ProcessPoolExecutor
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

from dbe import engine, runtime
from dbe.scenarios import dinner
from dbe.store import LeaseLost, Store, Tx
from dbe.worker import process
from examples.sut.server import Handler

BACKENDS = ["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])
SPAWN = mp.get_context("spawn")


@pytest.fixture(params=BACKENDS)
def queue(request, tmp_path, monkeypatch):
    tenant = secrets.token_hex(8)
    if request.param == "postgres":
        location = os.environ["DBE_TEST_POSTGRES"]
    else:
        location = str(tmp_path / "recovery.db")
    store = Store(location, secrets.token_bytes(32))
    store.migrate()
    release = engine.sign(engine.build(dinner()), store.key(tenant))
    with store.transaction(tenant, True) as tx:
        tx.publish(release, "dynamic", True)
    receipts = tmp_path / "receipts"
    monkeypatch.setenv("DBE_RECEIPTS", str(receipts))
    monkeypatch.setenv("DBE_SUT_REVISION", "fixture-1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        endpoint = f"http://127.0.0.1:{server.server_port}/context"
        monkeypatch.setenv("DBE_SUT_URL", endpoint)
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        try:
            yield store, tenant, release, receipts
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _stop_worker(store, tenant, count, ambiguous):
    original_run = engine.run
    original_invoke = runtime.invoke

    def crash_after_commit(*args, **kwargs):
        persist = kwargs.pop("on_row")
        n = 0

        def commit(row):
            nonlocal n
            persist(row)
            n += 1
            if n == count:
                os._exit(72)

        return original_run(*args, on_row=commit, **kwargs)

    def crash_before_commit(*args, **kwargs):
        original_invoke(*args, **kwargs)
        os._exit(72)

    with patch.object(engine, "run", crash_after_commit):
        if ambiguous:
            with patch.object(runtime, "invoke", crash_before_commit):
                process(store, tenant, "crash")
        else:
            process(store, tenant, "crash")


def _crash(queue, count=2, ambiguous=False, adapter="http", job=None):
    store, tenant, release, _ = queue
    if job is None:
        with store.transaction(tenant, True) as tx:
            job = tx.enqueue(release["id"], adapter, adapter)["id"]
    child = SPAWN.Process(target=_stop_worker, args=(store, tenant, count, ambiguous))
    child.start()
    try:
        child.join(timeout=20)
        assert child.exitcode == 72
    finally:
        if child.is_alive():
            child.kill()
            child.join()
    with store.transaction(tenant, True) as tx:
        assert tx.job(job)["status"] == "running"
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=? AND id=?", tenant, job)
    return job


@pytest.mark.parametrize("committed", [2, 7])
def test_http_crash_reuses_rows_and_settles_once(queue, committed):
    store, tenant, release, receipts = queue
    if committed == 7:
        # No revision pin is needed when every result is already durable.
        with patch.dict(os.environ, DBE_SUT_REVISION=""):
            job = _crash(queue, committed)
            assert process(store, tenant, "new")
    else:
        job = _crash(queue, committed)
        with ProcessPoolExecutor(3, mp_context=SPAWN) as pool:
            attempts = [
                pool.submit(process, store, tenant, f"node-{n}") for n in range(3)
            ]
            assert sum(f.result(timeout=30) for f in attempts) == 1
    with store.transaction(tenant, True) as tx:
        state = tx.job(job)
        assert state["status"] == "completed"
        assert state["generation"] == 2
        assert state["progress"] == state["total"] == 7
        report = state["report"]
        assert engine.replay(report, release, store.key(tenant)) == report
        assert report["metrics"]["strict"] == 1
        assert tx.checkpoints(job) == report["rows"]
        assert len(tx.checkpoints(job, 1)) == committed
        assert len(tx.checkpoints(job, 2)) == 7 - committed
        assert tx.audit_valid()
        assert sum(e["action"] == "run.completed" for e in tx.audit()) == 1
        stale = {"id": job, "generation": 1}
        with pytest.raises(LeaseLost):
            tx.finish(stale)
        with pytest.raises(LeaseLost):
            tx.checkpoint(stale, report["rows"][0])
    calls = [json.loads(line) for line in receipts.read_text().splitlines()]
    assert [row["invocation"] for row in calls] == [
        row["attempts"][0]["invocation"] for row in report["rows"]
    ]


def test_two_successive_crashes_retain_independent_generations(queue):
    store, tenant, _, _ = queue
    job = _crash(queue, 2, adapter="rule")
    _crash(queue, 1, adapter="rule", job=job)
    with patch.object(runtime, "invoke", wraps=runtime.invoke) as invoke:
        assert process(store, tenant, "third")
        assert invoke.call_count == 4
    with store.transaction(tenant) as tx:
        assert tx.job(job)["status"] == "completed"
        assert [len(tx.checkpoints(job, n)) for n in (1, 2, 3)] == [2, 1, 4]


@pytest.mark.parametrize(
    "case",
    ["inflight", "unpinned", "drift", "missing", "corrupt", "cursor", "withdrawn"],
)
def test_external_recovery_requires_unambiguous_bound_prefix(queue, case, monkeypatch):
    store, tenant, release, receipts = queue
    if case == "unpinned":
        monkeypatch.delenv("DBE_SUT_REVISION")
    job = _crash(queue, ambiguous=case == "inflight")
    before = receipts.read_bytes()
    assert len(before.splitlines()) == (1 if case == "inflight" else 2)
    if case == "drift":
        monkeypatch.setenv("DBE_SUT_REVISION", "fixture-2")
    with store.transaction(tenant, True) as tx:
        if case == "missing":
            tx.execute("DELETE FROM checkpoints WHERE tenant=? AND position=1", tenant)
        if case == "corrupt":
            tx.execute("UPDATE checkpoints SET body='{}' WHERE tenant=?", tenant)
        if case == "cursor":
            tx.execute("UPDATE jobs SET snapshot_cursor='{}' WHERE tenant=?", tenant)
        if case == "withdrawn":
            tx.transition(release["id"], False)
    process(store, tenant, "new")
    assert receipts.read_bytes() == before
    with store.transaction(tenant) as tx:
        state = tx.job(job)
        assert state["status"] == ("cancelled" if case == "withdrawn" else "dead")
        assert state["report"] is None
        assert tx.audit_valid()


@pytest.mark.parametrize("step", ["stage", "finish"])
def test_transient_ack_failure_recovers_without_dispatch(queue, step):
    store, tenant, release, receipts = queue
    with store.transaction(tenant, True) as tx:
        job = tx.enqueue(release["id"], "http", "http")["id"]
    with patch.object(Tx, step, side_effect=OSError("transient")):
        assert process(store, tenant, "first")
    before = receipts.read_bytes()
    assert len(before.splitlines()) == 7
    assert process(store, tenant, "second") is (step == "stage")
    with store.transaction(tenant) as tx:
        assert tx.job(job)["status"] == "completed"
        assert tx.audit_valid()
    assert receipts.read_bytes() == before


def test_lease_owner_and_generation_fence_during_takeover(queue):
    store, tenant, release, _ = queue
    with store.transaction(tenant, True) as tx:
        job = tx.enqueue(release["id"], "rule", "rule")["id"]
        stale = tx.claim("a", resumable=True)
        with pytest.raises(LeaseLost):
            tx.checkpoint(dict(stale, worker="b"), {"item": "bad"})
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)
        newer = tx.claim("b", resumable=True)
        assert newer["generation"] == 2
        for operation in (tx.fence, tx.finish, tx.fail):
            with pytest.raises(LeaseLost):
                operation(stale)
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)
        assert tx.claim("c", resumable=True)["generation"] == 3
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)
        assert tx.claim("d", resumable=True) is None
        assert tx.job(job)["status"] == "dead"
        assert tx.audit_valid()
