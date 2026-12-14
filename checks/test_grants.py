"""Current processing permission is distinct from a synthetic event-time grant."""

import json
import os
import secrets

import pytest
from fastapi.testclient import TestClient

from dbe.api import create_app
from dbe.scenarios import dinner
from dbe.store import Conflict, LeaseLost, digest
from dbe.worker import process

P = "/api/v1"
BACKENDS = ["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])


@pytest.fixture(params=BACKENDS)
def client(request, tmp_path, monkeypatch):
    tenant = secrets.token_hex(8)
    admin, reviewer, other = (secrets.token_urlsafe(24) for _ in range(3))
    users = {
        admin: {"tenant": tenant, "role": "admin"},
        reviewer: {"tenant": tenant, "role": "reviewer"},
        other: {"tenant": tenant + "x", "role": "admin"},
    }
    location = (
        os.environ["DBE_TEST_POSTGRES"]
        if request.param == "postgres"
        else str(tmp_path / "test.db")
    )
    monkeypatch.setenv("DBE_DATABASE", location)
    monkeypatch.setenv("DBE_SIGNING_KEY", secrets.token_hex(32))
    monkeypatch.setenv("DBE_TOKENS", json.dumps(users))
    monkeypatch.setenv("DBE_WORKER", "0")
    monkeypatch.setenv("DBE_SEED", "0")
    monkeypatch.setenv("DBE_RETENTION_DAYS", "30")
    with TestClient(create_app(), headers={"Authorization": "Bearer " + admin}) as c:
        yield (
            c,
            tenant,
            {"Authorization": "Bearer " + reviewer},
            {"Authorization": "Bearer " + other},
        )


def test_stop_across_history_cache_and_running_worker(client, monkeypatch):
    c, tenant, reviewer, other = client
    store = c.app.state.store
    s = dinner()
    s["title"] = "REMOVED_FIXTURE"
    sid = P + "/scenarios/dinner"
    key = {"Idempotency-Key": "original"}
    assert c.post(P + "/scenarios", json=s, headers=key).is_success
    rel = c.post(P + "/releases", json={"scenario": s}).json()
    rid = rel["id"]
    body = {"release_id": rid, "candidate": "rule"}
    jid = c.post(P + "/runs", json=body).json()["id"]
    run = P + "/runs/" + jid
    assert process(store, tenant, "worker")
    assert c.post(run + "/replay", headers={"Idempotency-Key": "old"}).is_success
    c.post(P + "/runs", json=body)
    with store.transaction(tenant, True) as tx:
        lease = tx.claim("taken")
    assert lease
    # Independent rows must keep their idempotency guarantees across a stop or purge.
    alt = c.post(P + "/releases", json={"scenario": dict(dinner(), id="kept")}).json()
    second = dict(body, release_id=alt["id"])
    stable = {"Idempotency-Key": "kept"}
    saved = c.post(P + "/runs", json=second, headers=stable).json()
    assert c.post(P + "/scenarios", json=s, headers=other).is_success
    stop = sid + "/stop-processing"
    reason = {"reason": "withdrawn"}
    assert c.post(stop, json=reason, headers=reviewer).status_code == 403
    response = c.post(stop, json=reason)
    assert response.status_code == 200, response.text
    assert c.post(stop, json=reason).json() == response.json()
    assert c.get(sid, headers=other).json() == s
    release = P + "/releases/" + rid
    for path in (
        sid,
        sid + "?revision=1",
        sid + "/versions",
        sid + "/changes",
        release,
        release + "/export",
        run,
        run + "/checkpoints",
        run + "/export",
        P + f"/releases/compare?left={rid}&right={alt['id']}",
    ):
        assert c.get(path).status_code == 404, path
    for path, payload, headers in (
        (P + "/scenarios", s, key),
        (run + "/replay", None, {"Idempotency-Key": "old"}),
        (release + "/rollback", None, {}),
        (P + "/runs", body, {}),
        (P + "/releases", {"scenario": s}, {}),
        (P + "/preview", {"scenario": s}, {}),
        (sid + "/observations", s["observations"][0], {}),
        (P + "/experiments/compare", {"scenario": s}, {}),
    ):
        assert c.post(path, json=payload, headers=headers).status_code == 404, path
    for path in ("/scenarios", "/releases", "/runs", "/bootstrap"):
        text = c.get(P + path).text
        assert "REMOVED_FIXTURE" not in text
        if path != "/bootstrap":
            assert jid not in text and rid not in text
        else:
            assert all(j["id"] != jid for j in c.get(P + path).json()["runs"])
    assert c.get(P + "/bootstrap").json()["overview"]["environments"] == 1
    with store.transaction(tenant, True) as tx:
        assert tx.job(lease["id"])["status"] == "cancelled"
        with pytest.raises(LeaseLost):
            tx.fence(lease)
        with pytest.raises(Conflict):
            tx.save(s)
        assert tx.audit_valid()
    metrics = c.get("/metrics").text
    assert 'dbe_jobs{status="queued"} 1' in metrics
    assert 'dbe_jobs{status="completed"} 0' in metrics
    assert 'dbe_jobs{status="cancelled"} 0' in metrics
    assert "dbe_oldest_queued_seconds " in metrics
    assert "dbe_processing_pending 1" in metrics
    assert c.delete(sid).status_code == 409
    monkeypatch.setenv("DBE_RETENTION_DAYS", "0")
    assert c.delete(sid).is_success
    assert c.post(P + "/scenarios", json=s, headers=key).status_code == 404
    assert c.post(P + "/runs", json=second, headers=stable).json() == saved
    assert c.get(P + "/audit/verify").json()["valid"]


def test_disposition_requires_separate_receipts_and_local_purge(client, monkeypatch):
    c, tenant, reviewer, other = client
    sid = P + "/scenarios/dinner"
    assert c.post(P + "/scenarios", json=dinner()).is_success
    stop = c.post(sid + "/stop-processing", json={"reason": "expired"})
    assert stop.is_success
    path = P + "/processing-stops/" + stop.json()["scope"]
    assert c.get(path, headers=other).status_code == 404
    assert c.get(path, headers=reviewer).status_code == 403
    assert c.get(path).json()["pending"] == [
        "backups",
        "candidate",
        "exports",
        "online",
    ]
    for target in ["candidate", "exports", "backups"]:
        data = {
            "target": target,
            "disposition": "not_applicable",
            "evidence_sha256": digest([target, tenant]),
        }
        assert (
            c.post(path + "/receipts", json=data, headers=reviewer).status_code == 403
        )
        assert (
            c.post(path + "/receipts", json={**data, "target": "online"}).status_code
            == 422
        )
        assert (
            c.post(
                path + "/receipts", json={**data, "evidence_sha256": "x"}
            ).status_code
            == 422
        )
        assert c.post(path + "/receipts", json=data).is_success
        assert c.post(path + "/receipts", json=data).is_success
        assert (
            c.post(
                path + "/receipts", json={**data, "evidence_sha256": digest("new")}
            ).status_code
            == 409
        )
    assert c.get(path).json()["pending"] == ["online"]
    monkeypatch.setenv("DBE_RETENTION_DAYS", "0")
    assert c.delete(sid).is_success
    report = c.get(path).json()
    assert report["pending"] == [] and report["external_deletion_verified"] is False
    assert "dinner" not in json.dumps(report)
    assert c.get(P + "/audit/verify").json()["valid"]
