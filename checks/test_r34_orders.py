"""Native order commands and atomic publication over real tenant transactions."""

import os
import secrets
from copy import deepcopy

import pytest

from dbe import r34
from dbe import r34_ledger as ledger
from dbe import r34_orders as orders
from dbe.store import Conflict, Store
from probes.r34_replay import proposed, task_for

BACKENDS = ["sqlite"] + (["postgres"] if os.getenv("DBE_TEST_POSTGRES") else [])


@pytest.fixture(params=BACKENDS)
def host(request, tmp_path):
    url = (
        str(tmp_path / "orders.db")
        if request.param == "sqlite"
        else os.environ["DBE_TEST_POSTGRES"]
    )
    key = secrets.token_bytes(32)
    store = Store(url, key)
    ledger.install(store)
    return store, "sample-" + secrets.token_hex(12), key


def at(minute):
    return f"2026-12-17T10:{minute:02d}:00+08:00"


def task(index):
    story = orders.example("hall")
    old = story["booking"]
    story["booking"] = f"booking.room-{index}"
    for row in story["observations"]:
        if row["entity"] == old:
            row["entity"] = story["booking"]
    return task_for(story, story["steps"][1])


def open_orders(host, count=2):
    store, tenant, _ = host
    ids = []
    for i in range(count):
        q = r34.Review.model_validate(task(i))
        with store.transaction(tenant, True) as tx:
            response = orders.create(tx, f"start-{i}", task=q)
            assert response == orders.create(tx, f"start-{i}", task=q)
            ids.append(response["order"])
    return ids


def batch(ids, *, version="v2", minute=10, rev=1):
    catalog = task(0)["merchant"]["versions"]
    if version == "v3":
        # Only a new optional, not covered by the original receipt.
        spec = deepcopy(catalog["v1"])
        spec["optional"].append("sign")
    else:
        spec = catalog[version]
    return orders.Publication(
        recipient="hall",
        purpose="reserve",
        version=version,
        base="v1",
        definition=spec,
        at=at(minute),
        revisions=dict.fromkeys(ids, rev),
    )


def queue(tx, oid):
    data = orders.view(tx, oid)
    claim = proposed(task(0), orders.example("hall")["steps"][1]["eligible"])
    request = orders.Submit.model_validate(
        dict(revision=data["revision"], plan_id=data["plan_id"], candidates=[claim])
    )
    return orders.change(tx, oid, "queue", "queue-1", request)


def test_atomic_publication_rejects_missing_extra_and_stale_orders(host):
    store, tenant, _ = host
    ids = open_orders(host)
    for subset in (ids[1:], ids + ["o-unregistered"]):
        with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
            orders.publish(tx, "push", batch(subset))
    stale = batch(ids)
    stale.revisions[max(ids)] += 1
    with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
        orders.publish(tx, "push", stale)
    with store.transaction(tenant, True) as tx:
        for oid in ids:
            assert orders.view(tx, oid)["revision"] == 1
        saved = orders.publish(tx, "push", batch(ids))
    with store.transaction(tenant, True) as tx:
        assert orders.publish(tx, "push", batch(ids)) == saved
        for oid in ids:
            data = orders.view(tx, oid)
            assert data["revision"] == 2
            assert data["version"] == "v2"
            assert data["consented"] == "v1"
            assert data["eligible"] == {"size": "8", "hall": "北厅"}
            assert data["removed"] == ["layout", "mic"]
            assert [e["action"] for e in data["history"]] == ["publish", "create"]
    for key, body in [("push", batch(ids, minute=15)), ("other", batch(ids))]:
        with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
            orders.publish(tx, key, body)


def test_fault_between_orders_rolls_back_the_entire_group(host, monkeypatch):
    store, tenant, _ = host
    ids = open_orders(host)
    writes = []
    original = ledger.write

    def partial(tx, oid, *args, **kwargs):
        if writes:
            raise RuntimeError("injected")
        result = original(tx, oid, *args, **kwargs)
        writes.append(oid)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "write", partial)
        with (
            pytest.raises(RuntimeError, match="injected"),
            store.transaction(tenant, True) as tx,
        ):
            orders.publish(tx, "retry", batch(ids))
    assert writes == [min(ids)]
    with store.transaction(tenant, True) as tx:
        for oid in ids:
            assert orders.view(tx, oid)["version"] == "v1"
            assert len(ledger.history(tx, oid)) == 1
        orders.publish(tx, "retry", batch(ids))
        assert all(orders.view(tx, oid)["revision"] == 2 for oid in ids)


@pytest.mark.parametrize("version,expected", [("v3", "queued"), ("v2", "invalidated")])
def test_queued_candidate_is_rechecked_at_publication_and_restart(
    host, version, expected
):
    store, tenant, key = host
    ids = open_orders(host, 1)
    oid = ids[0]
    with store.transaction(tenant, True) as tx:
        assert queue(tx, oid)["queue_status"] == "queued"
        plan = orders.view(tx, oid)["plan_id"]
    with Store(store.location, key).transaction(tenant, True) as tx:
        orders.publish(tx, "switch", batch(ids, rev=2, version=version))
        view = orders.view(tx, oid)
        assert view["queue"]["status"] == expected
        assert view["plan_id"] != plan
        assert "sign" not in view["eligible"]
        verify = orders.Revision(revision=3)
        if expected == "queued":
            assert set(view["retained"]) == {"layout", "hall", "size", "mic"}
            receipt = orders.change(tx, oid, "verify", "verify-once", verify)
            assert receipt["queue_status"] == "verified"
            assert orders.change(tx, oid, "verify", "verify-once", verify) == receipt
            assert "candidate" not in ledger.load(tx, oid)[1]["queue"]
        else:
            assert "candidate" not in ledger.load(tx, oid)[1]["queue"]
            with pytest.raises(Conflict):
                orders.change(tx, oid, "verify", "verify-once", verify)


def permission(minute, verb):
    stamp = at(minute)
    return dict(
        task(0)["observations"][0],
        id=f"permission{minute}",
        event_id=f"grant{minute}",
        kind="permission",
        text=verb + " hall",
        source="form",
        revision=minute,
        available_at=stamp,
        observed_at=stamp,
        occurred_at=stamp,
        valid_from=stamp,
    )


def test_transient_revoke_restore_cannot_resurrect_old_queue(host):
    store, tenant, _ = host
    oid = open_orders(host, 1)[0]
    with store.transaction(tenant, True) as tx:
        queue(tx, oid)
        updates = [permission(6, "撤销授权"), permission(7, "恢复授权")]
        advance = orders.Advance(revision=2, at=at(8), updates=updates)
        orders.change(tx, oid, "advance", "delta1", advance)
        v = orders.view(tx, oid)
        assert v["status"] == "ready" and "hall" in v["eligible"]
        assert v["queue"]["status"] == "invalidated"
        advance = orders.Advance(
            revision=3, at=at(10), updates=[permission(9, "撤销授权")]
        )
        orders.change(tx, oid, "advance", "delta2", advance)
        v = orders.view(tx, oid)
        assert v["status"] == "abstain" and "hall" not in v["eligible"]
        assert "北厅" not in str(v)


def test_catalog_immutability_and_no_policy_in_individual_advance(host):
    store, tenant, _ = host
    ids = open_orders(host, 1)
    update = batch(ids)
    update.definition["purpose"] = "changed"
    with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
        orders.publish(tx, "replace", update)
    row = next(
        o for o in orders.example("hall")["observations"] if o["kind"] == "policy"
    )
    with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
        req = orders.Advance(revision=1, at=at(10), updates=[row])
        orders.change(tx, ids[0], "advance", "single", req)
    with store.transaction(tenant) as tx:
        assert orders.view(tx, ids[0])["revision"] == 1


def test_close_removes_active_membership_and_tenants_cannot_share_orders(host):
    store, tenant, _ = host
    a, b = open_orders(host)
    with store.transaction(tenant + "-other", True) as tx:
        with pytest.raises(LookupError):
            orders.view(tx, a)
        foreign = orders.create(tx, "start-0", task=r34.Review.model_validate(task(0)))
        assert foreign["order"] != a
    with store.transaction(tenant, True) as tx:
        queue(tx, a)
        close = orders.Revision(revision=2)
        receipt = orders.change(tx, a, "close", "end", close)
        assert receipt == orders.change(tx, a, "close", "end", close)
        assert ledger.load(tx, a) == (3, {"closed": True})
        with pytest.raises(LookupError):
            orders.view(tx, a)
        with pytest.raises(Conflict):
            orders.change(tx, a, "verify", "after", orders.Revision(revision=3))
        orders.publish(tx, "remaining", batch([b]))
        assert orders.view(tx, b)["version"] == "v2"
    with store.transaction(tenant + "-other") as tx:
        assert orders.view(tx, foreign["order"])["version"] == "v1"


def test_later_order_must_use_current_catalog_and_fresh_clock(host):
    store, tenant, _ = host
    ids = open_orders(host, 1)
    with store.transaction(tenant, True) as tx:
        orders.publish(tx, "first-batch", batch(ids))
    for stale in (task(1), task(2)):
        if stale["booking"].endswith("-1"):
            stale["as_of"] = at(11)
        else:
            stale["merchant"]["initial_version"] = "v2"
        with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
            orders.create(tx, "late", task=r34.Review.model_validate(stale))
    current = task(3)
    current["as_of"] = at(12)
    current["merchant"]["initial_version"] = "v2"
    grant = next(o for o in current["observations"] if o["kind"] == "consent")
    grant.update(
        text="授权 v2",
        occurred_at=at(11),
        observed_at=at(11),
        available_at=at(11),
        valid_from=at(11),
    )
    current["consent_digests"] = {grant["event_id"]: r34.consent_digest(current, "v2")}
    with store.transaction(tenant, True) as tx:
        oid = orders.create(tx, "late", task=r34.Review.model_validate(current))[
            "order"
        ]
        state = orders.view(tx, oid)
        assert state["version"] == state["consented"] == "v2"
        assert "sign" in state["eligible"] and "layout" not in state["eligible"]


def test_backdated_initial_consent_and_its_late_redelivery_are_rejected(host):
    store, tenant, _ = host
    ids = open_orders(host, 1)
    with store.transaction(tenant, True) as tx:
        orders.publish(tx, "first-batch", batch(ids))
    q = task(7)
    q["as_of"] = at(11)
    q["merchant"]["initial_version"] = "v2"
    grant = next(o for o in q["observations"] if o["kind"] == "consent")
    grant["text"] = "授权 v2"
    receipts = {grant["event_id"]: r34.consent_digest(q, "v2")}
    q["consent_digests"] = receipts
    with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
        orders.create(tx, "too-early", task=r34.Review.model_validate(q))
    q["observations"].remove(grant)
    q["consent_digests"] = {}
    with store.transaction(tenant, True) as tx:
        oid = orders.create(tx, "recreate", task=r34.Review.model_validate(q))["order"]
    grant.update(available_at=at(12))
    body = orders.Advance(
        revision=1, at=at(12), updates=[grant], consent_digests=receipts
    )
    with pytest.raises(Conflict), store.transaction(tenant, True) as tx:
        orders.change(tx, oid, "advance", "lategrant", body)
    with store.transaction(tenant) as tx:
        assert orders.view(tx, oid)["status"] == "blocked"
