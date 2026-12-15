"""Context R3.1. Every case owns a new database."""

import multiprocessing as mp
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from checks.pg_integration import binaries
from dbe.context_store import ContextStore
from dbe.r3_contract import Binding
from dbe.store import Conflict, LeaseLost, Store, required

AT = "2026-01-10T15:00:00+08:00"
FIELDS = {"place": "home", "minutes": "45"}
B = Binding(
    tenant_id="alpha",
    task_id="task",
    revision=1,
    scene="fitness",
    principal="one",
    recipient="fitness",
    entity="job",
    purpose="workout",
    policy_version="default",
    grant_version="grant",
    snapshot_id="snap",
    trace_id="trace",
)


@pytest.fixture(scope="module")
def cluster():
    # Same loopback-only setup as checks.pg_integration. Never target a supplied database.
    if os.getenv("DBE_R3_PG") != "1":
        yield None
        return
    with TemporaryDirectory() as root:
        binary = binaries()
        secret = Path(root) / "pw"
        password = secrets.token_hex(24)
        secret.write_text(password)
        data = Path(root) / "pg"
        subprocess.run(
            [
                binary / "initdb",
                "-D",
                data,
                "-U",
                "postgres",
                "-A",
                "scram-sha-256",
                "--pwfile",
                secret,
                "-E",
                "UTF8",
                "--locale",
                "C",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ctl = [binary / "pg_ctl", "-D", data]
        subprocess.run(
            [
                *ctl,
                "-l",
                Path(root) / "pg.log",
                "-o",
                f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
                "start",
            ],
            check=True,
        )
        try:
            yield f"postgresql://postgres:{password}@127.0.0.1:{port}/"
        finally:
            subprocess.run([*ctl, "-m", "fast", "stop"], check=True)


def new_database(cluster, path: Path) -> Store:
    if cluster:
        import psycopg
        from psycopg import sql

        name = "r3_" + secrets.token_hex(8)
        with psycopg.connect(cluster + "postgres", autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        return Store(cluster + name, b"x" * 32)
    return Store(str(path), b"x" * 32)


@pytest.fixture
def db(tmp_path: Path, cluster) -> Store:
    return new_database(cluster, tmp_path / "r3.db")


@pytest.fixture
def c(db: Store) -> ContextStore:
    db.migrate()
    db.migrate()
    return ContextStore(db, "alpha")


def queue(c: ContextStore) -> str:
    assert c.advance(B, 0, "evt", AT)
    c.decide(B, "ready", "", "plan", "decision")
    return c.enqueue(B, "plan", "decision", FIELDS)["delivery_id"]


def test_duplicate_and_stale(c: ContextStore):
    ident = queue(c)
    assert not c.advance(B, 0, "evt", AT)
    assert c.enqueue(B, "plan", "decision", FIELDS)["delivery_id"] == ident
    with pytest.raises(Conflict):
        c.enqueue(B, "plan", "decision", dict(FIELDS, minutes="20"))
    lease = c.claim(ident, "worker")
    assert lease
    updated = B.model_copy(update={"revision": 2, "snapshot_id": "next"})
    assert c.advance(updated, 1, "evt2", AT)
    with pytest.raises(Conflict):
        c.dispatch(B, ident, lease["lease_token"], FIELDS)
    assert c.delivery(ident)["invalidated"]
    assert not c.claim(ident, "worker")


def dispatch(c: ContextStore, ident: str) -> str:
    lease = c.claim(ident, "worker")
    assert lease
    token = lease["lease_token"]
    assert c.dispatch(B, ident, token, FIELDS)["status"] == "dispatched"
    return token


def expire(c: ContextStore, ident: str):
    with c.db.transaction(c.tenant_id, True) as tx:
        tx.execute(
            "UPDATE r3_outbox SET lease_until=0 WHERE tenant=? AND delivery_id=?",
            tx.tenant,
            ident,
        )


def test_tenant_scope_and_atomic_cas(c: ContextStore):
    other = ContextStore(c.db, "beta")
    assert c.advance(B, 0, "evt", AT)
    assert not other.current(B.task_id)
    with pytest.raises(Conflict):
        other.advance(B, 0, "evt", AT)
    assert other.advance(B.model_copy(update={"tenant_id": "beta"}), 0, "evt", AT)
    for patch in (
        {"entity": "another"},
        {"principal": "another"},
        {"recipient": "another"},
        {"purpose": "another"},
        {"policy_version": "another"},
    ):
        with pytest.raises(Conflict):
            c.advance(B.model_copy(update={"revision": 2, **patch}), 1, "evil", AT)
    with pytest.raises(Conflict):
        c.advance(
            B.model_copy(update={"revision": 2}), 1, "old", "2026-01-10T14:00:00+08:00"
        )
    with pytest.raises(Conflict):
        c.advance(B.model_copy(update={"snapshot_id": "other"}), 0, "evt", AT)

    def compete(i):
        try:
            return c.advance(B.model_copy(update={"revision": 2}), 1, f"evt{i}", AT)
        except Conflict:
            return False

    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(compete, range(6))) == 1
    assert required(c.current(B.task_id))["revision"] == 2
    assert required(other.current(B.task_id))["revision"] == 1


def test_concurrent_claim_and_late_receipt(c: ContextStore):
    ident = queue(c)
    with ProcessPoolExecutor(3, mp_context=mp.get_context("spawn")) as pool:
        leases = list(pool.map(partial(c.claim, ident), ["one", "two", "three"]))
    (first,) = [x for x in leases if x]
    expire(c, ident)
    second = required(c.claim(ident, "other"))
    assert second["attempts"] == 2
    with pytest.raises(LeaseLost):
        c.dispatch(B, ident, first["lease_token"], FIELDS)
    with pytest.raises(Conflict):
        c.dispatch(B, ident, second["lease_token"], {"minutes": "45"})
    c.dispatch(B, ident, second["lease_token"], FIELDS)
    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(lambda i: c.receive_local(ident, FIELDS), range(6))) == 1
    c.invalidate(B, "revoked")
    assert required(c.current(B.task_id))["status"] == "blocked"
    assert c.delivery(ident)["status"] == "unknown"
    with pytest.raises(Conflict):
        c.receive_local(ident, FIELDS)
    with ThreadPoolExecutor(6) as pool:
        replies = list(pool.map(lambda i: c.receipt(ident, "r", "succeeded"), range(6)))
    assert all(x["invalidated"] and x["status"] == "succeeded" for x in replies)
    assert required(c.current(B.task_id))["reason"] == "revoked"
    with pytest.raises(Conflict):
        c.receipt(ident, "r", "failed")
    with pytest.raises(LookupError):
        ContextStore(c.db, "beta").delivery(ident)
    with c.db.transaction("alpha") as tx:
        assert len(tx.all("SELECT * FROM r3_receipts WHERE tenant=?", tx.tenant)) == 1
        assert required(
            tx.one("SELECT disposed_at FROM r3_local WHERE tenant=?", tx.tenant)
        )["disposed_at"]


def test_unknown_requires_reconciliation(c: ContextStore):
    ident = queue(c)
    dispatch(c, ident)
    expire(c, ident)
    assert not c.claim(ident, "other")
    assert c.delivery(ident)["status"] == "unknown"
    with pytest.raises(Conflict):
        c.retry(B, ident, confirmed_absent=False)
    c.retry(B, ident, confirmed_absent=True)
    token = dispatch(c, ident)
    assert c.receive_local(ident, FIELDS)
    c.unknown(ident, token)
    with pytest.raises(Conflict):
        c.retry(B, ident, confirmed_absent=True)
    assert c.receipt(ident, "one", "received")["status"] == "received"
    assert c.receipt(ident, "two", "succeeded")["status"] == "succeeded"
    assert c.receipt(ident, "one", "received")["status"] == "succeeded"
    assert c.receipt(ident, "three", "corrected")["status"] == "corrected"


def test_policy_race_and_rollback(c: ContextStore):
    ident = queue(c)
    token = required(c.claim(ident, "test"))["lease_token"]
    config = {"purpose": "workout", "allowed": ["place"]}
    with pytest.raises(ValueError):
        c.draft_policy("fitness", dict(config, allowed=["private"]), "operator", "a")
    first = c.draft_policy("fitness", config, "operator", "a")["version"]
    assert c.draft_policy("fitness", config, "operator", "a")["version"] == first
    with pytest.raises(Conflict):
        c.draft_policy("fitness", dict(config, allowed=["minutes"]), "operator", "a")
    stale = c.draft_policy("fitness", config, "operator", "b")["version"]
    assert not c.active_policy("fitness")
    with pytest.raises(Conflict):
        c.approve_policy("fitness", first, "approver")
    for v in (first, stale):
        c.request_policy("fitness", v, "operator")
    with pytest.raises(Conflict):
        c.approve_policy("fitness", first, "operator")
    c.approve_policy("fitness", first, "approver")
    with pytest.raises(Conflict):
        c.approve_policy("fitness", stale, "approver")
    with pytest.raises(Conflict):
        c.dispatch(B, ident, token, FIELDS)
    assert c.delivery(ident)["invalidated"]
    b = B.model_copy(update={"policy_version": first, "revision": 2})
    c.advance(b, 1, "next", AT)
    c.decide(b, "ready", "", "p", "d")
    with pytest.raises(Conflict):
        c.enqueue(b, "p", "d", FIELDS)
    c.invalidate(b, "revoked")
    second = c.draft_policy(
        "fitness", dict(config, allowed=["minutes"]), "operator", "c"
    )["version"]
    c.request_policy("fitness", second, "operator")
    c.approve_policy("fitness", second, "approver")
    rollback = c.rollback_policy("fitness", first, "operator", "rollback")
    assert rollback["status"] == "draft" and rollback["config"] == config
    assert rollback["version"] not in (first, second)
    c.request_policy("fitness", rollback["version"], "operator")
    c.approve_policy("fitness", rollback["version"], "approver")
    assert required(c.current(b.task_id))["reason"] == "revoked"
    assert len([p for p in c.policies("fitness") if p["status"] == "approved"]) == 1
    with pytest.raises(Conflict):
        c.enqueue(b, "p", "d", {"place": "home"})


def test_rollback_no_partial_invalidation(c: ContextStore, monkeypatch):
    from dbe.store import Tx

    ident = queue(c)
    original = Tx.execute

    def fail(self, sql, *args):
        if sql.startswith("INSERT INTO r3_tasks"):
            raise RuntimeError("simulated failure")
        return original(self, sql, *args)

    with monkeypatch.context() as m:
        m.setattr(Tx, "execute", fail)
        with pytest.raises(RuntimeError, match="simulated failure"):
            c.advance(B.model_copy(update={"revision": 2}), 1, "next", AT)
    assert c.delivery(ident)["status"] == "queued"
    assert required(c.current(B.task_id))["revision"] == 1
    assert c.advance(B.model_copy(update={"revision": 2}), 1, "next", AT)


def test_restart_after_receiver_commit(c: ContextStore):
    ident = queue(c)
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
import multiprocessing as mp
from functools import partial
from checks.test_context_store_r3 import ContextStore, Store, dispatch, FIELDS
c=ContextStore(Store(os.environ['R3_URI'], b'x'*32),'alpha')
ident=os.environ['R3_IDENT']
dispatch(c,ident)
assert c.receive_local(ident,FIELDS)
os._exit(29)
""",
        ],
        env={**os.environ, "R3_URI": c.db.location, "R3_IDENT": ident},
        timeout=15,
    )
    assert child.returncode == 29
    expire(c, ident)
    recovered = ContextStore(Store(c.db.location, b"x" * 32), "alpha")
    assert recovered.delivery(ident)["status"] == "unknown"
    assert not recovered.claim(ident, "again")
    assert recovered.local_received(ident) and not recovered.receive_local(
        ident, FIELDS
    )
    recovered.receipt(ident, "one", "received")
    assert recovered.receipt(ident, "two", "succeeded")["status"] == "succeeded"


def test_upgrade_and_restore(db: Store, cluster, tmp_path: Path):
    from dbe.deploy_db import verify_schema
    from dbe.store import digest

    migrations = Path(__file__).resolve().parents[1] / "dbe" / "migrations"
    with db.transaction("__migrations__", True) as tx:
        tx.execute(
            "CREATE TABLE migrations (version TEXT PRIMARY KEY,digest TEXT NOT NULL)"
        )
        for file in sorted(migrations.glob("00[1-5]_*.sql")):
            script = file.read_text("utf-8")
            for statement in script.split(";"):
                if statement.strip():
                    tx.execute(statement)
            tx.execute("INSERT INTO migrations VALUES (?,?)", file.stem, digest(script))
    with db.transaction("alpha", True) as tx:
        tx.log("synthetic", "old", "migration")
    db.migrate()
    db.migrate()
    verify_schema(db)
    c = ContextStore(db, "alpha")
    ident = queue(c)
    dispatch(c, ident)
    c.receive_local(ident, FIELDS)
    c.receipt(ident, "ok", "succeeded")
    restored = new_database(cluster, tmp_path / "restored.db")
    if db.pg:
        from psycopg.conninfo import conninfo_to_dict

        opts = {k: str(v) for k, v in conninfo_to_dict(db.location).items()}
        env = {
            **os.environ,
            "PGUSER": opts["user"],
            "PGPASSWORD": opts["password"],
            "PGHOST": opts["host"],
            "PGPORT": opts["port"],
        }
        backup = tmp_path / "backup.dump"
        subprocess.run(
            [binaries() / "pg_dump", "-Fc", "-f", backup, opts["dbname"]],
            env=env,
            check=True,
            timeout=30,
        )
        subprocess.run(
            [
                binaries() / "pg_restore",
                "--exit-on-error",
                "-d",
                str(conninfo_to_dict(restored.location)["dbname"]),
                backup,
            ],
            env=env,
            check=True,
            timeout=30,
        )
    else:
        from contextlib import closing

        with (
            closing(sqlite3.connect(db.location)) as source,
            closing(sqlite3.connect(restored.location)) as target,
        ):
            source.backup(target)
    restored.migrate()
    verify_schema(restored)
    with restored.transaction("alpha") as tx:
        assert tx.audit_valid() and tx.audit()[0]["object_id"] == "old"
    reopened = ContextStore(restored, "alpha")
    assert reopened.local_received(ident)
    assert reopened.delivery(ident)["status"] == "succeeded"
    assert not reopened.advance(B, 0, "evt", AT)
    assert not reopened.claim(ident, "other")


def test_audit_projection_and_denominator(c: ContextStore):
    assert c.summary("fitness") == dict(
        n=0, suppressed=False, counts={}, mean_ms=None, unassessed=0
    )
    ident = queue(c)
    c.event(B, "C1", "ok", "SECRET_RAW_TEXT", 8)
    c.event(B, "D2", "ready", "selected", 12, at="2026-01-10T15:01:00+08:00")
    with pytest.raises(ValueError):
        c.event(B, "SECRET", "ok")
    dispatch(c, ident)
    c.receive_local(ident, FIELDS)
    c.receipt(ident, "ok", "succeeded")
    events = c.events("task", 1)
    assert events[-1]["status"] == "succeeded"
    assert all(
        row["revision"] == 1 and row["trace_id"] == events[0]["trace_id"]
        for row in events
    )
    assert (
        next(e for e in events if e["stage"] == "D2")["event_at"]
        == "2026-01-10T15:01:00+08:00"
    )
    assert events[0]["recorded_at"] != events[0]["event_at"]
    assert next(e for e in events if e["stage"] == "C1")["reason"] == "other"
    assert all(
        text not in str(events)
        for text in ["SECRET_RAW_TEXT", ident, "principal", "recipient", "home"]
    )
    assert not ContextStore(c.db, "beta").events("task")
    assert c.summary("fitness") == dict(
        n=None, suppressed=True, counts={}, mean_ms=None, unassessed=None
    )
    for status in ("blocked", "abstain", "clarify", "unchanged"):
        b = B.model_copy(update={"task_id": status})
        c.advance(b, 0, "evt", AT, status)
        c.event(b, "C2", status, "", 2)
    assert c.summary("fitness", "default") == dict(
        n=5,
        suppressed=False,
        counts={"ready": 1, "blocked": 1, "abstain": 1, "clarify": 1, "unchanged": 1},
        mean_ms=4,
        unassessed=4,
    )
    assert c.summary("fitness", "other")["n"] == 0
    assert c.summary("ride")["n"] == 0


def test_retired_grant_cannot_be_reactivated(c: ContextStore):
    queue(c)
    c.invalidate(B, "revoked")
    b = B.model_copy(update={"revision": 2, "snapshot_id": "changed"})
    c.advance(b, 1, "next", AT)
    with pytest.raises(Conflict):
        c.decide(b, "ready", "", "newplan", "newdecision")
    c.decide(b, "blocked", "revoked")
    fresh = b.model_copy(update={"revision": 3, "grant_version": "nextgrant"})
    c.advance(fresh, 2, "new", AT)
    c.decide(fresh, "ready", "", "newplan", "newdecision")
    assert c.enqueue(fresh, "newplan", "newdecision", FIELDS)["status"] == "queued"


def test_delayed_revocation_fences_only_same_grant(c: ContextStore):
    queue(c)
    b = B.model_copy(update={"revision": 2, "snapshot_id": "new"})
    c.advance(b, 1, "refresh", AT)
    c.decide(b, "ready", "", "p2", "d2")
    ident = c.enqueue(b, "p2", "d2", FIELDS)["delivery_id"]
    with pytest.raises(Conflict):
        c.invalidate(B.model_copy(update={"trace_id": "other"}), "revoked")
    assert c.claim(ident, "w")
    c.invalidate(B, "revoked")
    assert c.delivery(ident)["invalidated"]
    assert required(c.current("task"))["reason"] == "revoked"
    fresh = b.model_copy(update={"revision": 3, "grant_version": "newgrant"})
    c.advance(fresh, 2, "new", AT)
    c.decide(fresh, "ready", "", "p3", "d3")
    c.invalidate(B, "revoked")
    assert required(c.current("task"))["status"] == "ready"
