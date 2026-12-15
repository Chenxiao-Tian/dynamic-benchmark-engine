import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from checks.test_context_store_r3 import cluster as cluster
from checks.test_context_store_r3 import new_database
from dbe.context_delivery import verify_current, verify_projection
from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_provider import provide
from dbe.context_receipts import dispatch_local, enqueue_local, reconcile_local
from dbe.context_store import ContextStore
from dbe.context_types import Demo
from dbe.store import Conflict


@pytest.fixture
def db(tmp_path, cluster):
    data = new_database(cluster, tmp_path / "events.db")
    data.migrate()
    return ContextStore(data, "demo")


def sample(v="base", late=False):
    return fixture(Demo(variant=v, count=1, revoke_before_delivery=late))


def submit(db, x, key="first"):
    return run(x, storage=db, event_id=key, task_id="one")


def queue(db):
    x = sample()
    p = submit(db, x).permit
    assert p and p.projection["minutes"] == "45"
    d = enqueue_local(db, p, x.recheck_at, [])
    return x, p, d


def test_updated_grant_even_if_event_was_processed(db):
    x, p, d = queue(db)
    submit(db, sample(late=True))
    assert db.delivery(d)["invalidated"]
    assert db.current("one")["reason"] == "revoked"
    assert not db.local_received(d)
    with pytest.raises(Conflict):
        enqueue_local(db, p, x.recheck_at, [])


def test_prior_grant_does_not_revive(db):
    _, _, d = queue(db)
    assert not submit(db, sample("revoke"), "withdrawal").permit
    assert db.delivery(d)["invalidated"]
    assert not submit(db, sample("update"), "forgot").permit


@pytest.mark.parametrize("encoded", [False, True])
def test_after_use_withdrawal_and_disposition(db, encoded):
    x, p, d = queue(db)
    assert dispatch_local(db, p, d, x.recheck_at, [])["status"] == "succeeded"
    updates = sample(late=True).updates[:1]
    if encoded:
        updates[0].text = json.dumps(
            {"op": "撤销授权", "values": {"minutes": ""}}, ensure_ascii=False
        )
    with pytest.raises(Conflict):
        dispatch_local(db, p, d, x.recheck_at, updates)
    assert db.delivery(d)["invalidated"] and db.current("one")["reason"] == "revoked"
    with db.db.transaction(db.tenant_id) as tx:
        assert tx.one("SELECT disposed_at FROM r3_local WHERE delivery_id=?", d)[
            "disposed_at"
        ]
    assert not submit(db, sample("update"), "forgot").permit


def test_whole_packet_revoked_outside_selected_fields(db):
    x = sample("revoke")
    x.task.observations[-1].text = "撤销授权 partner"
    x.task.observations[0].access.append("demo02/fitness/workout")
    _, _, d = queue(db)
    assert not submit(db, x, "other").permit
    assert db.delivery(d)["invalidated"]
    seen = []

    def spy(req):
        seen.append(req)
        return provide(req)

    x.task.signal = "task_start"
    x.task.previous_at = None
    x.task.previous_brief = None
    y = run(x, provider=spy)
    assert y.permit and "partner" not in seen[0].allowed
    for o in seen[0].observations:
        assert "partner" not in o.text and o.access == ["demo01/fitness/workout"]


def test_no_projection_tamper_and_late_correction(db):
    _, old, ident = queue(db)
    x = sample("update")
    p = submit(db, x, "update").permit
    assert p and p.projection["minutes"] == "20"
    with pytest.raises(Conflict):
        verify_current(db, old, x.recheck_at, [])
    assert db.delivery(ident)["invalidated"]
    for changed in (
        {"place": "家"},
        dict(p.projection, minutes="45"),
        dict(p.projection, partner="单人"),
    ):
        with pytest.raises(Conflict):
            verify_projection(
                p.model_copy(update=dict(projection=changed)), x.recheck_at, []
            )
    late = (
        sample("update", True)
        .updates[0]
        .model_copy(update=dict(kind="fact", text="更正 minutes=15", revision=999))
    )
    with pytest.raises(Conflict):
        enqueue_local(db, p, x.recheck_at, [late])
    assert not db.local_received(ident)


def test_lost_receipt_concurrent_reconcile(db):
    x, p, d = queue(db)
    assert (
        dispatch_local(db, p, d, x.recheck_at, [], lose_receipt=True)["status"]
        == "unknown"
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda _: reconcile_local(db, d), range(10)))
    assert all(z["status"] == "succeeded" and z["attempts"] == 1 for z in rows)
    assert (
        sum(z["stage"] == "R" and z["status"] == "received" for z in db.events("one"))
        == 1
    )
    assert db.receipt(d, "local-change", "corrected")["status"] == "corrected"
    assert dispatch_local(db, p, d, x.recheck_at, [])["status"] == "corrected"


def test_idempotent_task_race(db):
    x = sample()
    with ThreadPoolExecutor(max_workers=4) as pool:
        attempts = list(pool.map(lambda _: submit(db, x), range(4)))
    assert sum(bool(a.permit) for a in attempts) == 1
    p = next(a.permit for a in attempts if a.permit)
    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens = list(
            pool.map(lambda _: enqueue_local(db, p, x.recheck_at, []), range(4))
        )
        assert len(set(tokens)) == 1
        list(pool.map(lambda d: dispatch_local(db, p, d, x.recheck_at, []), tokens))
    assert db.delivery(tokens[0])["status"] == "succeeded"
    assert (
        sum(z["stage"] == "R" and z["status"] == "received" for z in db.events("one"))
        == 1
    )


def test_same_event_with_new_fact_must_invalidate_old_delivery(db):
    x, p, d = queue(db)
    correction = (
        sample("base", True)
        .updates[0]
        .model_copy(update=dict(kind="fact", text="更正 minutes=15", revision=999))
    )
    x.updates = [correction]
    assert not submit(db, x).permit
    assert db.delivery(d)["invalidated"]
    assert not db.local_received(d)


def test_unauthorized_event_does_not_claim_a_revocation(db):
    x, p, d = queue(db)
    updates = sample(late=True).updates[:1]
    updates[0].access = ["other/fitness/workout"]
    assert dispatch_local(db, p, d, x.recheck_at, updates)["status"] == "succeeded"
    assert not db.delivery(d)["invalidated"]
