"""Offline checks for the private, identity-bound merchant mount."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import time
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from checks.test_context_store_r3 import cluster as cluster
from checks.test_context_store_r3 import new_database
from dbe.context_profiles import PROFILES
from dbe.context_store import ContextStore
from dbe.merchant_host import MerchantStore, create_merchant_app
from dbe.store import Tx
from probes.merchant_host import DRAFT, client, identity, witness
from probes.merchant_host import FIT as MOUNT

FIT = "/api/r3/merchant/fitness"
ORIGIN = "https://merchant.invalid"


def test_no_browser_identity_or_demo_routes(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    app, _ = portal
    c = TestClient(app)
    response = c.get(FIT, headers={"X-Tenant": "north", "X-Role": "approver"})
    assert response.status_code == 401
    assert "north" not in response.text and "approver" not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    for path in ("/session", "/merchant", "/api/r3/consume", "/api/r3/review", "/docs"):
        assert c.get(path).status_code == 404


@pytest.fixture
def portal(tmp_path: Path, cluster: str | None) -> tuple[FastAPI, MerchantStore]:
    location = new_database(cluster, tmp_path / "isolated.sqlite").location
    db = MerchantStore(location, secrets.token_bytes(32))
    db.migrate()
    return create_merchant_app(db, origin=ORIGIN), db


def test_two_tenant_approval_and_atomic_evidence(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    report = witness(portal[1])
    for name in ("north", "south"):
        for key in ("candidate", "control"):
            data = report[name][key]
            assert data["complete"] == 3 and data["missing"] == 0
            assert data["counts"]["ready"] == 3
            assert set(data) == {
                "complete",
                "missing",
                "counts",
                "n",
                "unassessed",
                "mean_ms",
            }
        assert report[name]["outbox_rows"] == 0
        assert report[name]["trials"] == 1


def test_scope_lifetime_and_role_authority(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    app, db = portal
    valid = identity()
    assert client(app, valid.model_dump()).get(MOUNT).status_code == 401
    for grant in [
        identity(expires_at=int(time())),
        identity(not_before=int(time()) + 100),
        identity(scenes=("ride",)),
        identity(tenant="__migrations__"),
        valid.model_copy(update={"role": "consumer"}),
        valid.model_copy(update={"audience": "pilot"}),
    ]:
        resp = client(app, grant).get(MOUNT)
        assert (
            resp.status_code == 403 and resp.headers["X-DBE-Mode"] == "synthetic-only"
        )
    c = client(app, valid)
    assert c.get(MOUNT + "/approved/default").status_code == 409
    for header in (
        {"X-Actor": "FORBIDDEN"},
        {"X-Role": "approver"},
        {"X-Tenant": "south"},
        {"Origin": "https://foreign.invalid"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        resp = c.post(MOUNT + "/draft", json=DRAFT, headers=header)
        assert resp.status_code == 403 and "FORBIDDEN" not in resp.text
    assert c.get(MOUNT + "?tenant=south").status_code == 403
    for key in (
        "actor",
        "tenant",
        "role",
        "purpose",
        "observations",
        "brief",
        "policy",
    ):
        resp = c.post(MOUNT + "/draft", json={**DRAFT, key: "FORBIDDEN"})
        assert resp.status_code == 422 and "FORBIDDEN" not in resp.text
        assert set(resp.json()) == {"detail"}
    assert c.post(MOUNT + "/draft", content="foo").status_code == 415
    assert c.post(MOUNT + "/draft", json={"brief": "x" * 4096}).status_code == 413
    assert c.get(MOUNT + "/trial").status_code == 405
    assert c.get(MOUNT + "/export").status_code == 404
    assert ContextStore(db, "north").policies("fitness") == []


def test_control_evidence_mismatch_rolls_back_approval(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    app, db = portal
    author = client(app, identity())
    checker = client(app, identity(actor="second", role="approver"))
    v = author.post(MOUNT + "/draft", json=DRAFT).raise_for_status().json()["version"]
    ver = {"version": v}
    report = (
        author.post(MOUNT + "/trial", json={**ver, "token": "trial"})
        .raise_for_status()
        .json()
    )
    author.post(MOUNT + "/request", json=ver).raise_for_status()
    report["candidate"]["counts"]["ready"] += 1
    with db.transaction("north", True) as tx:
        tx.execute(
            "UPDATE r3_trials SET results=? WHERE tenant=? AND version=?",
            json.dumps(report),
            "north",
            v,
        )
    assert checker.post(MOUNT + "/approve", json=ver).status_code == 409
    assert ContextStore(db, "north").active_policy("fitness") is None
    assert author.get(MOUNT + "/approved/" + v).status_code == 409
    with db.transaction("north") as tx:
        assert tx.audit_valid()
        assert not any(e["action"] == "merchant.host.approve" for e in tx.audit())


def test_audit_failure_rolls_back_and_redacts(
    portal: tuple[FastAPI, MerchantStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, db = portal
    author = client(app, identity())

    def fail(*args: Any) -> None:
        raise RuntimeError("FORBIDDEN")

    with monkeypatch.context() as patch:
        patch.setattr(Tx, "log", fail)
        resp = author.post(MOUNT + "/draft", json=DRAFT)
        assert resp.status_code == 503
        assert "FORBIDDEN" not in resp.text and "north-author" not in resp.text
    assert ContextStore(db, "north").policies("fitness") == []
    assert author.post(MOUNT + "/draft", json=DRAFT).is_success


def test_parallel_scopes_and_scene_rights(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    app, db = portal
    names = ("north", "south")

    def run(tenant: str) -> str:
        c = client(app, identity(tenant=tenant, actor="id-" + tenant))
        assert c.get(MOUNT.replace("fitness", "ride")).status_code == 403
        body = c.post(MOUNT + "/draft", json=DRAFT).raise_for_status().json()
        dash = c.get(MOUNT).raise_for_status().json()
        assert dash["tenant"] == tenant and dash["policies"] == [
            {**body, "trial": None}
        ]
        assert dash["summary"]["n"] == 0
        assert not (
            {
                "creator",
                "requester",
                "approver",
                "token",
                "trace_id",
                "preview",
                "reference",
            }
            & body.keys()
        )
        return str(body["version"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(run, names)
    assert a != b
    for tenant in names:
        with db.transaction(tenant) as tx:
            assert tx.audit_valid() and len(tx.audit()) == 1


def test_old_policy_stops_resolving_and_rollback_needs_new_trial(
    portal: tuple[FastAPI, MerchantStore],
) -> None:
    app, db = portal
    author = client(app, identity())
    checker = client(app, identity(actor="second", role="approver"))

    def activate(token: str, allowed: list[str]) -> str:
        v = (
            author.post(
                MOUNT + "/draft", json={**DRAFT, "token": token, "allowed": allowed}
            )
            .raise_for_status()
            .json()["version"]
        )
        ver = {"version": v}
        author.post(MOUNT + "/trial", json={**ver, "token": token}).raise_for_status()
        author.post(MOUNT + "/request", json=ver).raise_for_status()
        checker.post(MOUNT + "/approve", json=ver).raise_for_status()
        result = author.get(MOUNT + "/approved/" + v).raise_for_status().json()
        assert set(result) == {"mode", "scene", "version", "purpose", "allowed"}
        assert (
            set(result["allowed"]) == set(allowed)
            and result["mode"] == "synthetic_only"
        )
        return str(v)

    v1 = activate(
        "version1", ["place", "minutes", "equipment", "format", "noise", "partner"]
    )
    v2 = activate("version2", ["place", "minutes", "equipment", "noise", "partner"])
    assert author.get(MOUNT + "/approved/" + v1).status_code == 409
    draft = (
        author.post(MOUNT + "/rollback", json={"token": "restore", "version": v1})
        .raise_for_status()
        .json()
    )
    assert draft["status"] == "draft" and draft["rollback_of"] == v1
    assert (
        author.post(MOUNT + "/request", json={"version": draft["version"]}).status_code
        == 409
    )
    assert author.get(MOUNT + "/approved/" + draft["version"]).status_code == 409
    assert author.get(MOUNT + "/approved/" + v2).is_success
    with db.transaction("north") as tx:
        assert tx.audit_valid() and tx.one("SELECT count(*) AS n FROM r3_outbox") == {
            "n": 0
        }


def test_finished_trial_cannot_be_reused_across_builds_or_configuration(
    portal: tuple[FastAPI, MerchantStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, db = portal
    author = client(app, identity())
    version = (
        author.post(MOUNT + "/draft", json=DRAFT).raise_for_status().json()["version"]
    )
    payload = {"version": version}
    trial = {**payload, "token": "trial"}
    result = author.post(MOUNT + "/trial", json=trial).raise_for_status().json()
    assert set(result) == {"control", "candidate", "version", "base_version"}
    monkeypatch.setattr("dbe.merchant_host._engine_tag", lambda: "different-build")
    newer = client(create_merchant_app(db, origin=ORIGIN), identity())
    assert newer.post(MOUNT + "/trial", json=trial).json() == result
    assert newer.post(MOUNT + "/request", json=payload).status_code == 409
    with db.transaction("north", True) as tx:
        tx.execute(
            "UPDATE r3_policies SET config=? WHERE tenant=? AND version=?",
            json.dumps({"purpose": "workout", "allowed": ["place"]}),
            "north",
            version,
        )
    assert author.post(MOUNT + "/request", json=payload).status_code == 409
    assert ContextStore(db, "north").policies("fitness")[0]["status"] == "draft"


@pytest.mark.parametrize("scene", list(PROFILES))
def test_all_scene_trials_minimal_projection(
    portal: tuple[FastAPI, MerchantStore], scene: str
) -> None:
    app, db = portal
    subject = client(app, identity(scenes=(scene,)))
    path = MOUNT.replace("fitness", scene)
    profile = PROFILES[scene]
    config = {
        "allowed": list(profile.labels),
        "token": "scene",
        "purpose": profile.purpose,
    }
    ver = (
        subject.post(path + "/draft", json=config).raise_for_status().json()["version"]
    )
    report = (
        subject.post(path + "/trial", json={"version": ver, "token": "commit"})
        .raise_for_status()
        .json()
    )
    assert report["candidate"]["n"] == report["control"]["n"] == 12
    assert report["candidate"]["missing"] == 0
    assert report["candidate"]["unassessed"] == 12
    dashboard = subject.get(path).raise_for_status().json()
    assert dashboard["policies"][0]["trial"] == report
    assert "_host" not in str(dashboard)
    with db.transaction("north") as tx:
        assert tx.one("SELECT count(*) AS n FROM r3_tasks") == {"n": 0}
        assert tx.one("SELECT count(*) AS n FROM r3_outbox") == {"n": 0}
        assert tx.audit_valid()
