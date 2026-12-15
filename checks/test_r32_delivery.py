"""Decision-window, scope invalidation and re-authorization regressions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from checks.test_context_store_r3 import cluster as cluster
from checks.test_context_store_r3 import new_database
from dbe.context_delivery import verify_current, verify_projection
from dbe.context_demo import fixture
from dbe.context_fence import ScopeContextStore
from dbe.context_flow import run
from dbe.context_provider import Batch, provide
from dbe.context_receipts import dispatch_local, enqueue_local
from dbe.context_types import Demo, Preview
from dbe.models import Observation
from dbe.package_review import select_package
from dbe.r3_contract import Batch as BoundBatch
from dbe.r3_contract import Permit, ProviderRequest
from dbe.store import Conflict


@pytest.fixture
def shared(tmp_path: Path, cluster: Any) -> ScopeContextStore:
    db = new_database(cluster, tmp_path / "tenant.db")
    db.migrate()
    return ScopeContextStore(db, "demo")


def sample() -> Preview:
    return fixture(Demo(variant="base", count=1))


def at(minute: int) -> str:
    return f"2026-12-08T15:{minute:02}:00+08:00"


def update(text: str, *, start: int = 1, end: int | None = None) -> Observation:
    first = fixture(Demo(variant="base", revoke_before_delivery=True)).updates[0]
    return first.model_copy(
        update=dict(
            text=text,
            kind="permission" if "授权" in text else "message",
            valid_from=at(start),
            valid_to=at(end) if end is not None else None,
        )
    )


def queue(
    db: ScopeContextStore, key: str, data: Preview | None = None
) -> tuple[Permit, str]:
    x = data or sample()
    result = run(x, tenant=db.tenant_id, task_id=key, event_id="start", storage=db)
    p = result.permit
    assert p, result.internal
    return p, enqueue_local(db, p, x.recheck_at, [])


@pytest.mark.parametrize(
    "message",
    [
        "更正 minutes=20",
        "更正 minutes=45",  # Same value, replacement proof.
        "撤销授权 minutes",
        "撤回 minutes",
        "更正 format=单次提示",
    ],
)
def test_intermediate_change_blocks_identical_terminal_state(message: str) -> None:
    x = sample()
    x.recheck_at = at(4)
    x.updates = [update(message, start=2, end=3)]
    result = run(x)
    assert result.internal["reason"] == "recheck_failed"
    assert not result.permit and not result.internal["preview"]


def test_known_future_timer_can_break_an_already_frozen_permit() -> None:
    x = sample()
    future = update("更正 minutes=20", start=2, end=3)
    x.task.observations.append(future)
    p = run(x).permit
    assert p
    assert verify_projection(p, at(1), []) == p.projection
    with pytest.raises(Conflict, match="stale_reference"):
        verify_projection(p, at(4), [])


def test_unrelated_noise_outside_scope_and_after_window_is_inert() -> None:
    p = run(sample()).permit
    assert p
    other = update("撤销授权 minutes")
    other.access = ["other/fitness/workout"]
    for event in [other, update("无关 通知"), update("更正 minutes=20", start=5)]:
        assert verify_projection(p, at(4), [event]) == p.projection


def test_transient_change_to_trimmed_claim_still_matters() -> None:
    def full(req: ProviderRequest) -> BoundBatch:
        return BoundBatch(binding=req.binding, candidates=provide(req).candidates[:1])

    p = run(sample(), provider=full).permit
    assert p and "partner" not in p.projection and "partner" in p.packet.fields
    with pytest.raises(Conflict, match="stale_reference"):
        verify_projection(p, at(4), [update("更正 partner=双人", end=3)])


def test_omitted_frozen_bonus_still_depends_on_its_proof() -> None:
    def no_bonus(req: ProviderRequest) -> BoundBatch:
        packets = [c for c in provide(req).candidates if "format" not in c.fields]
        return BoundBatch(binding=req.binding, candidates=packets)

    p = run(sample(), provider=no_bonus).permit
    assert p and "format" not in p.packet.fields and p.plan["optional"] == ["format"]
    with pytest.raises(Conflict, match="stale_reference"):
        verify_projection(p, at(4), [update("更正 format=分组提示")])


@pytest.mark.parametrize("selected", [None, "minutes", [None], ["minutes", "minutes"]])
def test_inconsistent_rubric_not_ranked_or_projected(selected: Any) -> None:
    p = run(sample()).permit
    assert p
    altered = dict(p.plan, selected=selected)
    assert select_package(p.task, altered, [p.packet])["status"] == "blocked"
    with pytest.raises(Conflict):
        verify_projection(p.model_copy(update={"plan": altered}), at(1), [])


def test_duplicate_event_revealing_temporary_change_retires_queue(
    shared: ScopeContextStore,
) -> None:
    p, did = queue(shared, "duplicate")
    x = sample()
    x.recheck_at = at(4)
    x.updates = [update("更正 minutes=20", end=3)]
    retry = run(x, task_id="duplicate", event_id="start", storage=shared)
    assert retry.internal["reason"] == "reference_changed"
    assert shared.delivery(did)["invalidated"]
    assert not shared.local_received(did)
    with pytest.raises(Conflict):
        enqueue_local(shared, p, at(4), [])


def revoke(shared: ScopeContextStore) -> None:
    outcome = run(
        fixture(Demo(variant="revoke")),
        task_id="control",
        event_id="withdraw",
        storage=shared,
    )
    assert not outcome.permit


def restored() -> Preview:
    x = fixture(Demo(variant="revoke", count=1))
    row = x.task.observations[-1]
    x.task.observations.append(
        row.model_copy(
            update=dict(
                text="恢复授权 minutes",
                revision=row.revision + 1,
                id="restore",
                event_id="restore",
                occurred_at=at(6),
                observed_at=at(6),
                available_at=at(6),
                valid_from=at(6),
            )
        )
    )
    x.task.at = at(6)
    x.task.signal = "task_start"
    x.task.previous_at = x.task.previous_brief = None
    x.recheck_at = at(7)
    return x


def test_shared_scope_invalidates_peers_preserves_unrelated_tasks_and_requires_history(
    shared: ScopeContextStore,
) -> None:
    finished, d1 = queue(shared, "finished")
    pending, d2 = queue(shared, "pending")
    other = ScopeContextStore(shared.db, "north")
    unaffected, d3 = queue(other, "pending")
    second = sample()
    second.task.principal = "other"
    for row in second.task.observations:
        row.access = ["other/fitness/workout"]
    second_user, d4 = queue(shared, "another", second)
    assert dispatch_local(shared, finished, d1, at(1), [])["status"] == "succeeded"
    assert shared.claim(d2, "test-lease")
    revoke(shared)
    for did in [d1, d2]:
        assert shared.delivery(did)["invalidated"]
    assert not shared.local_received(d2)
    with shared.db.transaction(shared.tenant_id) as tx:
        receipt = tx.one(
            "SELECT disposed_at FROM r3_local WHERE tenant=? AND delivery_id=?",
            tx.tenant,
            d1,
        )
        assert receipt and receipt["disposed_at"]
    with pytest.raises(Conflict):
        verify_current(shared, pending, at(6), [])
    assert dispatch_local(other, unaffected, d3, at(1), [])["status"] == "succeeded"
    assert dispatch_local(shared, second_user, d4, at(1), [])["status"] == "succeeded"
    # A new task cannot reuse an old grant by simply dropping the history.
    again = ScopeContextStore(shared.db, "demo")
    missing = run(sample(), task_id="other-task", event_id="forgot", storage=again)
    assert not missing.permit and missing.internal["reason"] == "revoked"
    p, d5 = queue(again, "restored", restored())
    assert dispatch_local(again, p, d5, at(7), [])["status"] == "succeeded"
    assert again.delivery(d2)["invalidated"]


def test_modified_permit_cannot_invalidate_siblings(shared: ScopeContextStore) -> None:
    p, did = queue(shared, "one")
    _, peer = queue(shared, "two")
    invalid = p.model_copy(update={"projection": {"minutes": "99"}})
    with pytest.raises(Conflict):
        verify_current(shared, invalid, at(1), [update("撤销授权 minutes")])
    assert not shared.delivery(did)["invalidated"]
    assert not shared.delivery(peer)["invalidated"]


def test_withdrawal_during_provider_call_prevents_late_decision(
    shared: ScopeContextStore,
) -> None:
    started, done = Event(), Event()

    def wait(req: ProviderRequest) -> Batch:
        started.set()
        assert done.wait(12)
        return provide(req)

    with ThreadPoolExecutor(1) as workers:
        task = workers.submit(
            run,
            sample(),
            task_id="working",
            storage=shared,
            event_id="start",
            provider=wait,
        )
        try:
            assert started.wait(12)
            revoke(shared)
        finally:
            done.set()
        with pytest.raises(Conflict):
            task.result()
    state = shared.current("working")
    assert state and state["invalidated"] and state["reason"] == "revoked"


def test_indivisible_source_not_usable_for_just_its_permitted_half() -> None:
    x = sample()
    x.task.observations[0].text = "确认 minutes=45;partner=单人"
    # The source record is usable when both claims are authorized.
    p = run(x).permit
    assert p
    allowed = [k for k in p.allowed if k != "partner"]
    assert "partner" not in p.packet.fields
    request = ProviderRequest(
        binding=p.binding,
        at=x.task.at,
        observations=x.task.observations,
        allowed=allowed,
    )
    result = provide(request)
    assert result.missing == {"mixed_scope": 1}
    assert not any("minutes" in c.fields for c in result.candidates)
    plan = dict(p.plan, forbidden=["partner"])
    verdict = select_package(x.task, plan, [p.packet])
    assert verdict["status"] == "abstain"
    assert "原文" in verdict["packages"][0]["reason"]
    with pytest.raises(Conflict, match="recheck_failed"):
        verify_projection(
            p.model_copy(update={"allowed": allowed, "plan": plan}), at(1), []
        )


@pytest.mark.parametrize(
    "visibility", ["other_principal", "other_entity", "later_delivery"]
)
def test_delivery_identity_is_local_to_observed_source_stream(visibility: str) -> None:
    original = run(sample())
    x = sample()
    first = x.task.observations[0]
    row = first.model_copy(update={"text": "更正 minutes=10"})
    if visibility == "other_principal":
        row.access = ["elsewhere/fitness/workout"]
    elif visibility == "other_entity":
        row.entity = "another"
    else:
        row.observed_at = row.available_at = at(5)
    x.task.observations.append(row)
    outcome = run(x)
    assert original.permit and outcome.permit
    assert original.permit.projection == outcome.permit.projection
    assert original.permit.plan == outcome.permit.plan
    if visibility == "later_delivery":
        # Once visible, conflicting identifiers must be quarantined.
        with pytest.raises((ValueError, Conflict)):
            verify_projection(outcome.permit, at(5), [])


def test_foreign_update_reusing_the_local_id_does_not_change_decision() -> None:
    p = run(sample()).permit
    assert p
    foreign = update("撤销授权 minutes")
    foreign.access = ["other/fitness/workout"]
    foreign.id = p.task.observations[0].id
    assert verify_projection(p, at(1), [foreign]) == p.projection


def test_redelivery_of_prior_withdrawal_after_explicit_restore_is_inert(
    shared: ScopeContextStore,
) -> None:
    revoke(shared)
    x = restored()
    p, did = queue(shared, "second-consent", x)
    replay = x.task.observations[-2].model_copy(
        update={"id": "delivery-again", "observed_at": at(7), "available_at": at(7)}
    )
    assert dispatch_local(shared, p, did, at(7), [replay])["status"] == "succeeded"
    assert not shared.delivery(did)["invalidated"]


def test_rejected_proof_never_gets_hit_or_bonus_credit() -> None:
    p = run(sample()).permit
    assert p
    stale = p.packet.model_copy(deep=True)
    stale.fields["minutes"].evidence = ["wrong"]
    verdict = select_package(p.task, p.plan, [stale])
    [row] = verdict["packages"]
    assert not row["matched"] and not row["bonus"] and row["score"] is None
    assert verdict["winner"] is None and not verdict["projection"]
