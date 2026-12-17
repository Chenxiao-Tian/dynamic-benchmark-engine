"""Exercise the R3.4 HTTP contract through real application lifetimes and SQLite."""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from dbe.r34_service import create_app
from probes.r34_examples import cases
from probes.r34_replay import proposed, task_for

API = "/api/r34"


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "r34.sqlite"
    monkeypatch.setenv("R34_DATABASE", str(path))
    monkeypatch.setenv("R34_SIGNING_KEY", secrets.token_hex(32))
    monkeypatch.delenv("DBE_TOKENS", raising=False)
    return path


@pytest.fixture
def client(database):
    with TestClient(create_app()) as session:
        yield session


def _post(client, path, body, key=None, *, expected=None):
    response = client.post(
        API + path, json=body, headers={"Idempotency-Key": key or secrets.token_hex(12)}
    )
    if expected is not None:
        assert response.status_code == expected, response.text
        return
    assert response.status_code in (200, 201), response.text
    receipt = response.json()
    assert {"order", "revision", "action", "queue_status"} <= receipt.keys()
    return receipt


def _create(client, scenario="gallery", key=None):
    return _post(client, "/demo/" + scenario, {}, key)


def _path(receipt):
    return "/orders/" + receipt["order"]


def _read(client, receipt):
    response = client.get(API + _path(receipt))
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["order"] == receipt["order"]
    assert state["revision"] == receipt["revision"]
    assert state["queue"]["status"] == receipt["queue_status"]
    assert isinstance(state["queue"]["reason"], str)
    return state


def _action(client, ref, name="next", key=None, *, expected=None):
    return _post(
        client,
        _path(ref) + "/" + name,
        {"revision": ref["revision"]},
        key,
        expected=expected,
    )


def test_catalog_and_unknown_resources(client):
    data = client.get(API + "/examples")
    assert data.status_code == 200
    expected = [
        dict(id=c["id"], title=c["title"], summary=c["summary"], total=len(c["steps"]))
        for c in cases()
    ]
    assert sorted(data.json()["examples"], key=lambda c: c["id"]) == sorted(
        expected, key=lambda c: c["id"]
    )
    _post(client, "/demo/not-found", {}, expected=404)
    assert client.get(API + "/orders/" + secrets.token_hex(16)).status_code == 404


@pytest.mark.parametrize("story", cases(), ids=lambda c: c["id"])
def test_all_handwritten_checkpoints(client, story):
    receipt = _create(client, story["id"])
    revisions = []
    for index, step in enumerate(story["steps"]):
        if index:
            receipt = _action(client, receipt)
        state = _read(client, receipt)
        assert state["case_id"] == story["id"]
        assert state["title"] == story["title"]
        assert state["summary"] == story["summary"]
        assert state["total"] == len(story["steps"])
        assert state["index"] == index
        for field in ("at", "event", "status", "eligible"):
            assert state[field] == step[field], (index, field)
        assert {
            "version",
            "consented",
            "trigger",
            "fields",
            "issues",
            "retained",
            "removed",
            "added",
            "rules",
        } <= state.keys()
        revisions.append(receipt["revision"])
        assert [e["revision"] for e in state["history"]] == revisions[::-1]
        assert state["history"][0]["action"] == receipt["action"]
        assert datetime.fromisoformat(state["history"][0]["at"]).utcoffset() is not None
        if state["status"] != "ready":
            _action(client, receipt, "queue-demo", expected=409)
            assert _read(client, receipt) == state
    _action(client, receipt, expected=409)
    assert _read(client, receipt) == state


@pytest.mark.parametrize("key", [None, "1234567", "a" * 129])
def test_post_key_required_and_bounded(client, key):
    headers = {} if key is None else {"Idempotency-Key": key}
    for path, body in [
        ("/demo/gallery", {}),
        (_path(_create(client)) + "/next", {"revision": 1}),
    ]:
        response = client.post(API + path, json=body, headers=headers)
        assert response.status_code in (400, 422), response.text


def test_schema_does_not_accept_forged_state(client):
    _post(client, "/demo/gallery", {"tenant": "other"}, expected=422)
    ref = _create(client)
    for body in (
        {},
        {"revision": True},
        {"revision": ref["revision"], "status": "ready"},
    ):
        _post(client, _path(ref) + "/next", body, expected=422)
    assert _read(client, ref)["index"] == 0


def test_idempotency_and_stale_revision(client):
    first = _create(client, key="create-key")
    assert _create(client, key="create-key") == first
    _post(client, "/demo/studio", {}, "create-key", expected=409)
    second = _action(client, first, key="advance-key")
    assert second["revision"] == first["revision"] + 1
    assert _action(client, first, key="advance-key") == second
    _action(client, second, key="advance-key", expected=409)
    _action(client, first, expected=409)
    state = _read(client, second)
    assert state["index"] == 1 and len(state["history"]) == 2


def test_restart_and_verified_receipts(database):
    with TestClient(create_app()) as client:
        first = _create(client, key="new-order")
        _action(client, first, "verify", expected=409)
        queued = _action(client, first, "queue-demo", "queue-order")
        assert queued["queue_status"] == "queued"
        before = _read(client, queued)
    assert database.is_file()
    with TestClient(create_app()) as restarted:
        assert _create(restarted, key="new-order") == first
        assert _action(restarted, first, "queue-demo", "queue-order") == queued
        assert _read(restarted, queued) == before
        verified = _action(restarted, queued, "verify", "check-order")
        assert verified["queue_status"] == "verified"
        assert _action(restarted, queued, "verify", "check-order") == verified
        assert _read(restarted, verified)["index"] == 0


@pytest.mark.parametrize(
    ("scenario", "queued_at", "removed", "old_value", "new_status"),
    [
        ("gallery", 2, "phone", "模拟分机 063", "abstain"),
        ("hall", 1, "layout", "草图甲", "ready"),
        ("studio", 2, "aid", "前臂托架", "needs_consent"),
        ("studio", 4, "aid", "坐姿支架", "clarify"),
        ("dispatch", 2, "lift", "手推车", "ready"),
    ],
)
def test_prior_packet_retired_even_if_order_stays_ready(
    client, scenario, queued_at, removed, old_value, new_status
):
    ref = _create(client, scenario)
    for _ in range(queued_at):
        ref = _action(client, ref)
    assert _read(client, ref)["eligible"][removed] == old_value
    queued = _action(client, ref, "queue-demo", "queue-before-change")
    assert queued["queue_status"] == "queued"
    next_ref = _action(client, queued)
    state = _read(client, next_ref)
    assert state["status"] == new_status
    assert state["queue"]["status"] == "invalidated"
    assert state["queue"]["reason"]
    assert removed not in state["eligible"]
    assert old_value not in json.dumps(state, ensure_ascii=False)
    # A retry can recover a historical receipt but must never restore the packet.
    assert _action(client, ref, "queue-demo", "queue-before-change") == queued
    _action(client, queued, "verify", expected=409)
    _action(client, next_ref, "verify", expected=409)
    assert _read(client, next_ref) == state
    if new_status == "ready":
        replacement = _action(client, next_ref, "queue-demo")
        assert _action(client, replacement, "verify")["queue_status"] == "verified"


@pytest.mark.parametrize("retry", [False, True])
def test_two_workers_only_one_advance(database, retry):
    # Independent app instances share the database, not a Python lock.
    with TestClient(create_app()) as first, TestClient(create_app()) as second:
        ref = _create(first)
        rendezvous = Barrier(2)

        def advance(session):
            rendezvous.wait(timeout=10)
            return session.post(
                API + _path(ref) + "/next",
                json={"revision": ref["revision"]},
                headers={
                    "Idempotency-Key": "same-request"
                    if retry
                    else secrets.token_hex(16)
                },
            )

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(advance, (first, second)))
        if retry:
            assert all(r.status_code == 200 for r in responses)
            assert responses[0].json() == responses[1].json()
        else:
            assert sorted(r.status_code for r in responses) == [200, 409]
        success = next(r.json() for r in responses if r.status_code == 200)
        assert success["revision"] == ref["revision"] + 1
        for session in (first, second):
            state = _read(session, success)
            assert state["index"] == 1 and len(state["history"]) == 2


def test_bearer_roles_and_tenant_isolation(database, monkeypatch):
    admin, reviewer, viewer = [secrets.token_hex(20) for _ in range(3)]
    accounts = {
        admin: {"tenant": "red", "role": "admin"},
        reviewer: {"tenant": "blue", "role": "reviewer"},
        viewer: {"tenant": "red", "role": "viewer"},
    }
    monkeypatch.setenv("DBE_TOKENS", json.dumps(accounts))
    with TestClient(create_app()) as client:
        assert client.get(API + "/examples").status_code == 401
        _post(client, "/demo/gallery", {}, expected=401)
        client.headers["Authorization"] = "Bearer " + admin
        red = _create(client, key="common-key")
        private = _read(client, red)
        client.headers["Authorization"] = "Bearer " + viewer
        assert client.get(API + _path(red)).status_code == 403
        _post(client, "/demo/gallery", {}, expected=403)
        _action(client, red, expected=403)
        client.headers["Authorization"] = "Bearer " + reviewer
        assert client.get(API + _path(red)).status_code == 404
        for action in ("next", "queue-demo", "verify"):
            _action(client, red, action, expected=404)
        blue = _create(client, "studio", key="common-key")
        assert _read(client, blue)["case_id"] == "studio"
        client.headers["Authorization"] = "Bearer " + admin
        assert _read(client, red) == private


def test_unauthenticated_demo_rejects_nonlocal_host(database):
    with TestClient(create_app(), base_url="https://demo.invalid") as client:
        assert client.get(API + "/examples").status_code == 403
        _post(client, "/demo/gallery", {}, expected=403)


@pytest.mark.parametrize(
    "scenario,index,added", [("hall", 3, {"sign"}), ("dispatch", 4, set())]
)
def test_legal_queue_survives_optional_addition_or_late_old_measurement(
    client, scenario, index, added
):
    ref = _create(client, scenario)
    for _ in range(index):
        ref = _action(client, ref)
    before = _read(client, ref)["eligible"]
    queued = _action(client, ref, "queue-demo")
    advanced = _action(client, queued)
    state = _read(client, advanced)
    assert state["status"] == "ready"
    assert before.items() <= state["eligible"].items()
    assert state["eligible"].keys() - before.keys() == added
    assert state["queue"]["status"] == "queued"
    assert _action(client, advanced, "verify")["queue_status"] == "verified"


def test_request_boundaries_and_retry_keys(client):
    ref = _create(client, key="12345678")
    second = _action(client, ref, key="k" * 128)
    _action(client, second, "queue-demo", key="k" * 128, expected=409)
    assert _read(client, second)["index"] == 1


@pytest.mark.parametrize(
    "scenario,index,after",
    [
        ("gallery", 0, "needs_consent"),
        ("gallery", 4, "abstain"),
        ("hall", 2, "ready"),
        ("hall", 4, "ready"),
        ("dispatch", 0, "clarify"),
        ("dispatch", 3, "ready"),
    ],
)
def test_new_or_changed_required_fields_force_replan(client, scenario, index, after):
    ref = _create(client, scenario)
    for _ in range(index):
        ref = _action(client, ref)
    queued = _action(client, ref, "queue-demo")
    advanced = _action(client, queued)
    state = _read(client, advanced)
    assert state["status"] == after
    assert state["queue"]["status"] == "invalidated"
    _action(client, advanced, "verify", expected=409)


def test_native_admin_publish_advance_and_candidate_gate(database, monkeypatch):
    admin, reviewer = (secrets.token_hex(24) for _ in range(2))
    accounts = {
        admin: {"tenant": "pilot", "role": "admin"},
        reviewer: {"tenant": "pilot", "role": "reviewer"},
    }
    monkeypatch.setenv("DBE_TOKENS", json.dumps(accounts))
    gallery = next(c for c in cases() if c["id"] == "gallery")
    first, change, consent = gallery["steps"][:3]
    original = task_for(gallery, first)
    signed = task_for(gallery, consent)
    with TestClient(create_app()) as client:
        client.headers["Authorization"] = "Bearer " + reviewer
        _post(client, "/orders", original, expected=403)
        assert client.get(API + "/schema").status_code == 403
        client.headers["Authorization"] = "Bearer " + admin
        assert API + "/policies/publish" in client.get(API + "/schema").json()["paths"]
        ref = _post(client, "/orders", original, "create-native")
        assert _post(client, "/orders", original, "create-native") == ref
        start = _read(client, ref)
        path = _path(ref)
        queue = dict(
            revision=ref["revision"],
            plan_id=start["plan_id"],
            candidates=[proposed(original, first["eligible"])],
        )
        queued = _post(client, path + "/queue", queue)
        assert queued["queue_status"] == "queued"
        payload = dict(
            recipient="gallery",
            purpose="reserve",
            base="v1",
            version="v2",
            at=change["at"],
            definition=gallery["merchant"]["versions"]["v2"],
            revisions={ref["order"]: queued["revision"]},
        )
        client.headers["Authorization"] = "Bearer " + reviewer
        _post(client, "/policies/publish", payload, expected=403)
        client.headers["Authorization"] = "Bearer " + admin
        published = _post(client, "/policies/publish", payload, "publish-gallery")
        assert (
            _post(client, "/policies/publish", payload, "publish-gallery") == published
        )
        updated = client.get(API + path).json()
        assert updated["revision"] == queued["revision"] + 1
        assert updated["queue"]["status"] == "invalidated"
        assert updated["version"] == "v2" and updated["consented"] == "v1"
        assert updated["status"] == "needs_consent"
        assert updated["eligible"] == first["eligible"]
        grant = next(o for o in signed["observations"] if o["text"] == "授权 v2")
        data = dict(
            revision=updated["revision"],
            at=consent["at"],
            updates=[grant],
            consent_digests={
                grant["event_id"]: signed["consent_digests"][grant["event_id"]]
            },
        )
        client.headers["Authorization"] = "Bearer " + reviewer
        _post(client, path + "/advance", data, expected=403)
        client.headers["Authorization"] = "Bearer " + admin
        advanced = _post(client, path + "/advance", data)
        snapshot = _read(client, advanced)
        assert snapshot["status"] == "ready" and snapshot["consented"] == "v2"
        assert snapshot["eligible"] == consent["eligible"]
        client.headers["Authorization"] = "Bearer " + reviewer
        candidate = proposed(signed, consent["eligible"])
        corrected = dict(
            revision=advanced["revision"],
            candidates=[candidate],
            plan_id=snapshot["plan_id"],
        )
        _post(
            client,
            path + "/queue",
            dict(corrected, plan_id=start["plan_id"]),
            expected=409,
        )
        requeued = _post(client, path + "/queue", corrected)
        verified = _action(client, requeued, "verify")
        assert verified["queue_status"] == "verified"
        _action(client, verified, "close", expected=403)
        client.headers["Authorization"] = "Bearer " + admin
        _action(client, verified, "close")
        assert client.get(API + path).status_code == 404
