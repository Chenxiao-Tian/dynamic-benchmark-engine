"""Portal tests with synthetic principals and an isolated, instrumented runner."""

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from dbe.context_profiles import PROFILES
from dbe.context_store import ContextStore
from dbe.context_types import Demo
from dbe.merchant_portal import merchant_router
from dbe.store import Store

FIT = "/api/r3/merchant/fitness"
DRAFT = {
    "token": "draft01",
    "purpose": "workout",
    "allowed": ["place", "minutes", "equipment", "format"],
}
AUDIT = {"x-test-role": "approver", "x-test-actor": "other"}
ALT = {"x-test-tenant": "second"}


def harness(tmp_path: Path) -> tuple[TestClient, Store, list[str]]:
    db = Store(str(tmp_path / "merchants.sqlite"))
    db.migrate()
    calls: list[str] = []

    def identity(req: Request) -> tuple[str, str, str]:
        return (
            req.headers.get("x-test-tenant", "first"),
            req.headers.get("x-test-actor", "first-operator"),
            req.headers.get("x-test-role", "operator"),
        )

    def simulate(tenant: str, demo: Demo, policy: dict[str, Any]) -> dict[str, Any]:
        assert (
            demo.scene == policy["scene"]
            and policy["purpose"] == PROFILES[demo.scene].purpose
        )
        calls.append(tenant)
        return {
            "status": "blocked" if demo.revoke_before_delivery else "ready",
            "missing": False,
            "reference": {"private": "NEVER-EXPOSE"},
        }

    app = FastAPI()
    app.include_router(merchant_router(db, identity, simulate))
    return TestClient(app), db, calls


def test_tenants_and_change_control(tmp_path: Path) -> None:
    client, db, calls = harness(tmp_path)
    assert client.get(FIT).json()["summary"]["n"] == 0
    first = ContextStore(db, "first")
    draft = client.post(FIT + "/draft", json=DRAFT).json()
    version = {"version": draft["version"]}
    assert first.active_policy("fitness") is None
    assert client.post(FIT + "/approve", json=version, headers=AUDIT).status_code == 409
    assert client.post(FIT + "/request", json=version).status_code == 409
    trial = {"token": "same", **version}
    assert client.post(FIT + "/trial", json=trial, headers=ALT).status_code == 404
    before = client.post(FIT + "/trial", json=trial)
    assert before.status_code == 200 and "NEVER-EXPOSE" not in before.text
    assert before.json()["candidate"]["complete"] == 6
    assert client.post(FIT + "/trial", json=trial).json() == before.json()
    assert calls == ["first"] * 24
    assert client.get(FIT, headers=ALT).json()["policies"] == []
    other = client.post(FIT + "/draft", json=DRAFT, headers=ALT).json()
    assert client.post(
        FIT + "/trial", json={"version": other["version"], "token": "same"}, headers=ALT
    ).is_success
    assert calls == ["first"] * 24 + ["second"] * 24
    assert client.post(FIT + "/request", json=version).is_success
    assert first.active_policy("fitness") is None
    assert client.post(FIT + "/approve", json=version).status_code == 403
    assert (
        client.post(
            FIT + "/approve", json=version, headers={"x-test-role": "approver"}
        ).status_code
        == 409
    )
    assert client.post(FIT + "/approve", json=version, headers=AUDIT).is_success
    assert first.active_policy("fitness")["version"] == version["version"]
    assert ContextStore(db, "second").active_policy("fitness") is None


def test_no_merchant_privilege_escalation(tmp_path: Path) -> None:
    client, _, _ = harness(tmp_path)
    for role in ["reviewer", "viewer", "consumer", "agent"]:
        headers = {"x-test-role": role}
        assert client.get(FIT, headers=headers).status_code == 403
        assert (
            client.post(FIT + "/draft", json=DRAFT, headers=headers).status_code == 403
        )
    assert client.post(FIT + "/draft", json=DRAFT, headers=AUDIT).status_code == 403
    for change in [
        {"tenant": "second"},
        {"actor": "other"},
        {"purpose": "advertising"},
        {"allowed": ["unauthorized"]},
        {"allowed": ["place", "place"]},
    ]:
        assert client.post(FIT + "/draft", json={**DRAFT, **change}).status_code == 422


def _publish(client: TestClient, version: str) -> None:
    key = {"version": version}
    assert client.post(FIT + "/trial", json={**key, "token": version}).is_success
    assert client.post(FIT + "/request", json=key).is_success
    assert client.post(FIT + "/approve", json=key, headers=AUDIT).is_success


def test_rollback_never_revives_a_revoked_task(tmp_path: Path) -> None:
    from dbe.context_demo import fixture
    from dbe.context_flow import bind

    client, db, _ = harness(tmp_path)
    first = ContextStore(db, "first")
    v1 = client.post(FIT + "/draft", json=DRAFT).json()["version"]
    _publish(client, v1)
    task = fixture(Demo(scene="fitness", variant="revoke")).task
    binding = bind("first", "revoked", 1, task, v1)
    first.advance(binding, 0, "withdrawal", task.at)
    first.invalidate(binding, "revoked")
    before = first.current("revoked")
    assert before and before["invalidated"]
    v2 = client.post(
        FIT + "/draft", json={**DRAFT, "token": "v2", "allowed": ["place"]}
    ).json()["version"]
    _publish(client, v2)
    rollback = client.post(
        FIT + "/rollback", json={"version": v1, "token": "restore"}
    ).json()
    assert rollback["rollback_of"] == v1 and rollback["status"] == "draft"
    assert first.active_policy("fitness")["version"] == v2
    assert (
        client.post(FIT + "/request", json={"version": rollback["version"]}).status_code
        == 409
    )
    _publish(client, rollback["version"])
    assert first.active_policy("fitness")["config"]["allowed"] == rollback["allowed"]
    assert first.current("revoked") == before


def test_small_groups_and_results_are_scoped(tmp_path: Path) -> None:
    from dbe.context_demo import fixture
    from dbe.context_flow import bind

    client, db, _ = harness(tmp_path)
    first = ContextStore(db, "first")
    task = fixture(Demo()).task
    for i in range(5):
        binding = bind("first", f"item-{i}", 1, task, "default")
        first.advance(binding, 0, f"event-{i}", task.at, "abstain")
        report = client.get(FIT).json()["summary"]
        if i < 4:
            assert report == {"n": None, "suppressed": True}
        else:
            assert report["n"] == 5 and report["counts"]["abstain"] == 5
            assert report["unassessed"] == 5
    assert client.get(FIT, headers=ALT).json()["summary"]["n"] == 0
    assert client.get(FIT.replace("fitness", "shopping")).json()["summary"]["n"] == 0
    assert client.get(FIT + "/export").status_code == 404


def test_stale_trial_cannot_promote_and_same_token_cannot_rebind(
    tmp_path: Path,
) -> None:
    client, _, _ = harness(tmp_path)
    first = client.post(FIT + "/draft", json=DRAFT).json()
    assert client.post(FIT + "/draft", json=DRAFT).json() == first
    old = {"version": first["version"]}
    assert client.post(FIT + "/trial", json={**old, "token": "already-used"}).is_success
    next_version = client.post(
        FIT + "/draft", json={**DRAFT, "token": "second"}
    ).json()["version"]
    assert (
        client.post(
            FIT + "/trial", json={"version": next_version, "token": "already-used"}
        ).status_code
        == 409
    )
    _publish(client, next_version)
    assert client.post(FIT + "/request", json=old).status_code == 409


def test_errors_and_failed_attempts_never_expose_debug_data(tmp_path: Path) -> None:
    db = Store(str(tmp_path / "isolated.db"))
    db.migrate()

    def fail(*args: Any) -> dict[str, Any]:
        raise RuntimeError("NEVER-EXPOSE")

    app = FastAPI()
    app.include_router(
        merchant_router(db, lambda req: ("first", "x", "operator"), fail)
    )
    client = TestClient(app)
    response = client.post(FIT + "/draft", json={**DRAFT, "actor": "NEVER-EXPOSE"})
    assert response.status_code == 422 and "NEVER-EXPOSE" not in response.text
    version = {"version": client.post(FIT + "/draft", json=DRAFT).json()["version"]}
    failed = client.post(FIT + "/trial", json={**version, "token": "interrupt"})
    assert failed.status_code == 503 and "NEVER-EXPOSE" not in failed.text
    assert client.post(FIT + "/request", json=version).status_code == 409
    assert client.get(FIT).json()["policies"][0]["trial"] is None
    with db.transaction("first") as tx:
        assert tx.audit_valid()
        assert "NEVER-EXPOSE" not in str(tx.audit())
        assert tx.one(
            "SELECT state,results FROM r3_trials WHERE tenant=?", "first"
        ) == {"state": "failed", "results": "{}"}


def test_simultaneous_submissions_share_one_trial(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    db = Store(str(tmp_path / "race.db"))
    db.migrate()
    started, release = Event(), Event()
    calls = []

    def delay(*args: Any) -> dict[str, Any]:
        calls.append(1)
        started.set()
        assert release.wait(5)
        return {"status": "ready", "missing": False}

    app = FastAPI()
    app.include_router(
        merchant_router(db, lambda req: ("first", "x", "operator"), delay)
    )
    client = TestClient(app)
    version = client.post(FIT + "/draft", json=DRAFT).json()["version"]
    body = {"version": version, "token": "concurrent"}
    with ThreadPoolExecutor(2) as pool:
        task = pool.submit(client.post, FIT + "/trial", json=body)
        try:
            assert started.wait(5)
            assert client.post(FIT + "/trial", json=body).status_code == 409
            assert (
                client.post(FIT + "/request", json={"version": version}).status_code
                == 409
            )
        finally:
            release.set()
        assert task.result().is_success
    assert client.post(FIT + "/trial", json=body).is_success
    assert len(calls) == 24


def test_projection_applies_to_stored_reports_and_retries(tmp_path: Path) -> None:
    import json

    client, db, _ = harness(tmp_path)
    version = client.post(FIT + "/draft", json=DRAFT).json()["version"]
    body = {"version": version, "token": "persist"}
    report = client.post(FIT + "/trial", json=body).json()
    report["trace_id"] = "NEVER-EXPOSE"
    report["control"]["private"] = "NEVER-EXPOSE"
    report["candidate"]["counts"]["unexpected"] = 1
    with db.transaction("first", True) as tx:
        tx.execute(
            "UPDATE r3_trials SET results=? WHERE tenant=? AND version=?",
            json.dumps(report),
            "first",
            version,
        )
    for response in [client.get(FIT), client.post(FIT + "/trial", json=body)]:
        assert response.is_success and "NEVER-EXPOSE" not in response.text
        assert "unexpected" not in response.text
