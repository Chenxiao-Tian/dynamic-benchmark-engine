"""Synthetic control plane tests. Use an empty DBE_TEST_POSTGRES for a second backend."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dbe.api import create_app
from dbe.engine import build, sign
from dbe.scenarios import dinner
from dbe.store import Conflict, LeaseLost, Store
from dbe.worker import process

P = "/api/v1"
BACKENDS = ["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])


def setup_env(monkeypatch, tmp_path: Path, seed=False, worker=False):
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "control.db"))
    monkeypatch.setenv("DBE_SEED", str(int(seed)))
    monkeypatch.setenv("DBE_WORKER", str(int(worker)))
    for k in ("DBE_TOKENS", "DBE_SIGNING_KEY", "DBE_RPM", "DBE_RETENTION_DAYS"):
        monkeypatch.delenv(k, raising=False)


def test_contract_and_durable_seed(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path, seed=True)
    with TestClient(create_app()) as c:
        schema = c.get("/openapi.json").json()
        assert schema["paths"][P + "/runs"]["post"]["security"] == [{"token": []}]
        assert (
            schema["components"]["schemas"]["Scenario"]["additionalProperties"] is False
        )
        assert c.get("/healthz").status_code == c.get("/readyz").status_code == 200
        x = c.get(P + "/bootstrap")
        assert len(x.headers["x-request-id"]) == 32
        data = x.json()
        assert len(data["recipes"]) >= 10 and len(data["runs"]) == 4
        assert all(r["status"] == "completed" for r in data["runs"])
        assert data["overview"]["observations"] == len(dinner()["observations"])
        assert len(c.get(P + "/runs?limit=2&offset=1").json()) == 2
        assert c.get(P + "/runs?limit=101").status_code == 422
        assert "dbe_worker_up" in c.get("/metrics").text
        assert c.get(P + "/audit/verify").json()["valid"]
    with TestClient(create_app()) as c:
        assert c.get(P + "/bootstrap").json()["runs"] == data["runs"]


def test_control_role_tenant_retention(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path)
    a, b, v = [secrets.token_hex(16) for _ in range(3)]
    accounts = {
        a: {"tenant": "one", "role": "admin"},
        b: {"tenant": "two", "role": "reviewer"},
        v: {"tenant": "one", "role": "viewer"},
    }
    monkeypatch.setenv("DBE_TOKENS", json.dumps(accounts))
    with TestClient(create_app()) as c:
        assert c.get(P + "/bootstrap").status_code == 401
        c.headers["Authorization"] = "Bearer " + a
        hidden = dinner()
        canary = "PRIVATE_" + secrets.token_hex(12)
        hidden["observations"][-2]["text"] = "确认 location=" + canary
        post = c.post(
            P + "/scenarios", json=hidden, headers={"Idempotency-Key": "first"}
        )
        assert post.status_code == 200 and canary in post.text
        assert c.delete(P + "/scenarios/dinner").status_code == 409
        c.headers["Authorization"] = "Bearer " + v
        state = c.get(P + "/bootstrap")
        assert (
            state.status_code == 200
            and canary not in state.text
            and state.json()["scenarios"] == []
        )
        for path in (
            "/view",
            "/audit",
            "/preview",
            "/runs",
            "/releases",
            "/scenarios",
            "/scenarios/dinner",
        ):
            assert c.get(P + path).status_code == 403
        c.headers["Authorization"] = "Bearer " + b
        assert c.get(P + "/scenarios/dinner").status_code == 404
        assert canary not in c.get(P + "/bootstrap").text
        assert c.delete(P + "/scenarios/dinner").status_code == 403
        c.headers["Authorization"] = "Bearer " + a
        monkeypatch.setenv("DBE_RETENTION_DAYS", "0")
        assert c.delete(P + "/scenarios/dinner").status_code == 200
        assert c.get(P + "/scenarios/dinner").status_code == 404
        assert canary not in c.get(P + "/audit").text
        with c.app.state.store.transaction("one") as tx:
            assert (
                tx.one("SELECT count(*) AS n FROM requests WHERE tenant=?", "one")["n"]
                == 0
            )
            assert (
                tx.one("SELECT count(*) AS n FROM deliveries WHERE tenant=?", "one")[
                    "n"
                ]
                == 0
            )


def test_versions_and_visibility(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path)
    with TestClient(create_app()) as c:
        s = dinner("B")
        assert c.post(P + "/scenarios", json=s).status_code == 200
        event = dinner()["observations"][3]
        path = P + "/scenarios/dinner/observations"
        edited = c.post(path, json=event).json()
        assert len(edited["observations"]) == 7
        assert c.post(path, json=event).json() == edited
        assert c.post(path, json={**event, "text": "另一个版本"}).status_code == 409
        assert len(c.get(P + "/scenarios/dinner/versions").json()) == 2
        assert (
            len(c.get(P + "/scenarios/dinner?revision=1").json()["observations"]) == 6
        )
        assert any(
            ch["delivery"] == event["id"] and ch["positive"]
            for ch in c.get(P + "/scenarios/dinner/changes").json()
        )
        projection = c.post(
            P + "/view", json={"scenario": edited, "at": s["fixed"][2]}
        ).json()
        assert all(o["event_id"] != "e3" for o in projection["observations"])
        assert projection["reference"]["fields"]["location"]["value"] == "B"
        compose = c.post(
            P + "/compose", json={"scenario": edited, "components": ["distractor"]}
        ).json()
        assert len(compose["observations"]) == 8


def test_ledger_and_lifecycle(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path)
    with TestClient(create_app()) as c:
        data = {"scenario": dinner()}
        preview = c.post(P + "/preview", json=data).json()
        assert preview["quality"]["validated"] == 7
        signed = c.post(P + "/releases", json=data).json()
        rid = signed["id"]
        path = P + "/releases/" + rid
        immutable = c.get(path + "/export").json()
        assert immutable["digest"] == signed["digest"]
        assert c.post(P + "/releases", json=data).json() == signed
        revised = c.post(path + "/revise", json={"scenario": dinner("B")}).json()
        assert revised["rebuild_equal"] and len(revised["invalidations"]) >= 3
        fixed = c.post(P + "/releases", json={**data, "strategy": "fixed"}).json()
        assert c.get(path).json()["status"] == "superseded"
        delta = c.get(
            P + "/releases/compare", params={"left": fixed["id"], "right": rid}
        ).json()
        assert len(delta["added"]) >= 1
        job = {"candidate": "rule", "release_id": rid}
        assert c.post(P + "/runs", json=job).status_code == 409
        assert c.post(path + "/rollback").json()["status"] == "active"
        ident = c.post(P + "/runs", json=job).json()["id"]
        assert c.post(P + "/runs/" + ident + "/cancel").json()["status"] == "cancelled"
        assert c.post(P + "/runs/" + ident + "/replay").status_code == 409
        item = immutable["bundle"]["tasks"][0]["id"]
        reason = "review-canary"
        audit = c.post(
            P + "/reviews",
            json={
                "scenario_id": "dinner",
                "item": item,
                "decision": "reject",
                "reason": reason,
            },
        )
        assert audit.status_code == 200 and reason not in audit.text
        assert c.post(path + "/rollback").status_code == 409
        assert c.post(P + "/runs", json=job).status_code == 409
        assert c.get(path + "/export").json() == immutable
        assert c.get(P + "/audit/verify").json()["valid"]


def test_idempotent_run_and_replay(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path, worker=True)
    with TestClient(create_app()) as c:
        rid = c.post(P + "/releases", json={"scenario": dinner()}).json()["id"]
        assert (
            c.post(
                P + "/candidates", json={"name": "control", "adapter": "rule"}
            ).status_code
            == 200
        )
        job = {"release_id": rid, "candidate": "control"}
        key = {"Idempotency-Key": "stable"}
        post = c.post(P + "/runs", json=job, headers=key)
        assert post.status_code == 200
        assert c.post(P + "/runs", json=job, headers=key).json() == post.json()
        assert (
            c.post(
                P + "/runs", json={**job, "candidate": "latest"}, headers=key
            ).status_code
            == 409
        )
        path = P + "/runs/" + post.json()["id"]
        for _ in range(100):
            state = c.get(path).json()
            if state["status"] == "completed":
                break
            time.sleep(0.03)
        report = state["report"]
        assert state["status"] == "completed" and report["metrics"]["strict"] == 1
        assert c.get(path + "/checkpoints").json() == report["rows"]
        assert c.get(path + "/export").json() == report
        assert c.post(path + "/replay").json() == report
        assert len(c.get(P + "/runs").json()) == 1
        first = report["rows"][0]["item"]
        assert c.post(P + "/runs", json={**job, "only": first}).json()["total"] == 1
        assert c.post(P + "/runs", json={**job, "only": "unknown"}).status_code == 409


def test_reject_unsafe_input_and_redact(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path)
    with TestClient(create_app()) as c:
        assert (
            c.get(P + "/bootstrap", headers={"host": "invalid.example"}).status_code
            == 403
        )
        assert (
            c.post(
                P + "/preview", headers={"origin": "https://other.example"}
            ).status_code
            == 403
        )
        assert (
            c.post(
                P + "/preview",
                content=b'{"a":1,"a":2}',
                headers={"Content-Type": "application/json"},
            ).status_code
            == 422
        )
        assert c.post(P + "/preview", content=b"x" * 1_000_001).status_code == 413
        leak = "PRIVATE_X_TEST"
        error = c.post(P + "/scenarios", json={**dinner(), "hidden": leak})
        assert error.status_code == 422 and leak not in error.text
        monkeypatch.setenv("DBE_RPM", "1")
        assert c.get(P + "/bootstrap").status_code == 429


@pytest.mark.parametrize("backend", BACKENDS)
def test_migrations_concurrency_and_recovery(tmp_path, backend):
    location = (
        os.environ["DBE_TEST_POSTGRES"]
        if backend == "postgres"
        else str(tmp_path / "portable.sqlite3")
    )
    store = Store(location, secrets.token_bytes(32))
    store.migrate()
    store.migrate()
    tenant = secrets.token_hex(12)
    bundle = build(dinner())
    rel = sign(bundle, store.key(tenant))
    with store.transaction(tenant, True) as tx:
        tx.publish(rel, "dynamic", True)
        job = tx.enqueue(rel["id"], "rule", "rule")

    def claim(worker):
        with store.transaction(tenant, True) as tx:
            return tx.claim(worker)

    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = [x for x in pool.map(claim, ["a", "b", "c", "d"]) if x]
    assert len(claims) == 1
    stale = claims[0]
    with store.transaction(tenant, True) as tx:
        tx.checkpoint(stale, {"item": "first_partial"})
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)
        tx.recover()
        assert tx.job(job["id"])["status"] == "queued"
        with pytest.raises(LeaseLost):
            tx.checkpoint(stale, {"item": "late_write"})
    assert process(store, tenant, "recovery")
    with store.transaction(tenant, True) as tx:
        result = tx.job(job["id"])
        assert result["status"] == "completed" and result["generation"] == 2
        assert len(tx.checkpoints(job["id"])) == 1 + len(result["report"]["rows"])
        assert tx.checkpoints(job["id"], 2) == result["report"]["rows"]
        assert tx.audit_valid()
        remote = tx.enqueue(rel["id"], "http", "http")
        tx.claim("remote")
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)
        tx.recover()
        assert tx.job(remote["id"])["status"] == "dead"
        tx.execute("UPDATE audit SET reason='tamper' WHERE tenant=? AND seq=1", tenant)
        assert not tx.audit_valid()
        tx.execute(
            "UPDATE jobs SET seal='bad' WHERE tenant=? AND id=?", tenant, job["id"]
        )
        with pytest.raises(Conflict):
            tx.job(job["id"])
    with store.transaction(tenant + "other") as tx:
        assert not tx.jobs() and not tx.scenarios()
        with pytest.raises(LookupError):
            tx.release(rel["id"])


def test_rollback_and_migration_checksum(tmp_path):
    location = str(tmp_path / "ledger.db")
    store = Store(location)
    store.migrate()
    with pytest.raises(RuntimeError), store.transaction("local", True) as tx:
        tx.save(dinner())
        raise RuntimeError("interrupted before commit")
    with store.transaction("local") as tx:
        assert not tx.scenarios()
    with store.transaction("local", True) as tx:
        tx.save(dinner())
    copied = str(tmp_path / "restored.db")
    with sqlite3.connect(location) as src, sqlite3.connect(copied) as dest:
        src.backup(dest)
    shutil.copyfile(location + ".key", copied + ".key")
    restored = Store(copied)
    restored.migrate()
    with restored.transaction("local") as tx:
        assert tx.audit_valid() and tx.scenario("dinner") == dinner()
    with restored.transaction("local", True) as tx:
        tx.execute("UPDATE migrations SET digest='modified'")
    with pytest.raises(Conflict):
        restored.migrate()


def test_gate_failure_is_closed(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path, seed=True, worker=True)
    monkeypatch.setattr("dbe.experiments.acceptance", lambda: {"passed": False})
    with TestClient(create_app()) as c:
        assert c.get("/readyz").status_code == 503
        assert c.get(P + "/releases").json() == []
        assert c.get(P + "/gate").json()["passed"] is False
        assert c.post(P + "/releases", json={"scenario": dinner()}).status_code == 503
        assert (
            c.post(
                P + "/runs", json={"candidate": "rule", "release_id": "foo"}
            ).status_code
            == 503
        )


def test_new_scope_invalidates_prior_draft(tmp_path, monkeypatch):
    setup_env(monkeypatch, tmp_path, seed=True)
    with TestClient(create_app()) as c:
        rid = c.get(P + "/releases").json()[0]["id"]
        s = dinner()
        s["observations"][3]["access"] = ["user/self/other"]
        assert c.post(P + "/scenarios", json=s).status_code == 200
        assert c.post(P + "/releases/" + rid + "/rollback").status_code == 409
        assert (
            c.post(
                P + "/releases",
                json={"scenario": dinner(), "budget": {"timeout_ms": 1000}},
            ).status_code
            == 409
        )
        assert (
            c.post(
                P + "/runs", json={"release_id": rid, "candidate": "rule"}
            ).status_code
            == 409
        )
        assert c.get(P + "/scenarios/dinner").json() == s


@pytest.mark.parametrize("backend", BACKENDS)
def test_authenticated_end_to_end(tmp_path, monkeypatch, backend):
    setup_env(monkeypatch, tmp_path, worker=True)
    token = secrets.token_urlsafe(24)
    accounts = {token: {"tenant": secrets.token_hex(8), "role": "admin"}}
    if backend == "postgres":
        monkeypatch.setenv("DBE_DATABASE", os.environ["DBE_TEST_POSTGRES"])
    monkeypatch.setenv("DBE_TOKENS", json.dumps(accounts))
    monkeypatch.setenv("DBE_SIGNING_KEY", secrets.token_hex(32))
    with TestClient(create_app(), headers={"Authorization": "Bearer " + token}) as c:
        s = dinner()
        rid = c.post(P + "/releases", json={"scenario": s}).json()["id"]
        item = c.get(P + "/releases/" + rid).json()["bundle"]["tasks"][0]["id"]
        for mode in ("snapshot", "push", "pull"):
            request = {"release_id": rid, "candidate": "rule", "mode": mode}
            if mode == "snapshot":
                request["only"] = item
            job = c.post(P + "/runs", json=request).json()
            path = P + "/runs/" + job["id"]
            for _ in range(100):
                state = c.get(path).json()
                if state["status"] == "completed":
                    break
                time.sleep(0.03)
            assert state["status"] == "completed"
            assert state["report"]["mode"] == mode
            assert len(state["report"]["rows"]) == (1 if mode == "snapshot" else 7)
            assert c.post(path + "/replay").json() == state["report"]
        assert (
            c.post(P + "/releases/" + rid + "/withdraw").json()["status"] == "withdrawn"
        )
        assert c.get(P + "/audit/verify").json()["valid"]
        monkeypatch.setenv("DBE_RETENTION_DAYS", "0")
        assert c.delete(P + "/scenarios/dinner").status_code == 200
        assert c.get(P + "/releases/" + rid).status_code == 404
        assert c.get(P + "/runs").json() == []
        assert c.get(P + "/audit/verify").json()["valid"]


def test_online_verified_backup_and_offline_restore(tmp_path, monkeypatch):
    from dbe.ops import backup, restore

    setup_env(monkeypatch, tmp_path, seed=True)
    db = Path(os.environ["DBE_DATABASE"])
    copy = tmp_path / "snapshot"
    target = tmp_path / "restored.sqlite3"
    with TestClient(create_app()) as c:
        archived = c.get(P + "/bootstrap").json()
        backup(db, copy)
    with pytest.raises(FileExistsError):
        restore(db, copy)
    shutil.copyfile(str(db) + ".key", str(target) + ".key")
    restore(target, copy)
    monkeypatch.setenv("DBE_DATABASE", str(target))
    with TestClient(create_app()) as c:
        assert c.get(P + "/bootstrap").json()["runs"] == archived["runs"]
        assert c.get(P + "/audit/verify").json()["valid"]
    corrupt = tmp_path / "corrupt.sqlite3"
    shutil.copyfile(str(db) + ".key", str(corrupt) + ".key")
    with copy.open("ab") as stream:
        stream.write(b"modified")
    with pytest.raises(ValueError):
        restore(corrupt, copy)
    assert not corrupt.exists()


@pytest.mark.parametrize("backend", BACKENDS)
def test_recover_sealed_report_without_another_call(tmp_path, backend, monkeypatch):
    from dbe.engine import run

    location = (
        os.environ["DBE_TEST_POSTGRES"]
        if backend == "postgres"
        else str(tmp_path / "resume.db")
    )
    store = Store(location, secrets.token_bytes(32))
    store.migrate()
    tenant = secrets.token_hex(12)
    release = sign(build(dinner()), store.key(tenant))
    with store.transaction(tenant, True) as tx:
        tx.publish(release, "dynamic", True)
        job = tx.enqueue(release["id"], "rule", "rule")
        lease = tx.claim("worker-A")
        assert lease is not None
    report = run(release, "rule", store.key(tenant))
    with store.transaction(tenant, True) as tx:
        for row in report["rows"]:
            tx.checkpoint(lease, row)
        tx.stage(lease, report)
        tx.execute("UPDATE jobs SET lease_until=0 WHERE tenant=?", tenant)

    def forbidden(*args, **kwargs):
        raise AssertionError("reconciliation re-invoked the SUT")

    monkeypatch.setattr("dbe.runtime.invoke", forbidden)
    with store.transaction(tenant, True) as tx:
        assert tx.job(job["id"])["report"] is None
        assert tx.claim("worker-B") is None
        assert tx.job(job["id"])["report"] == report
        with pytest.raises(LeaseLost):
            tx.finish(lease)
        tx.recover()
        assert len([row for row in tx.audit() if row["action"] == "run.completed"]) == 1
