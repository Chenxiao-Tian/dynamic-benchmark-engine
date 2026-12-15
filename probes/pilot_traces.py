"""Four audited, local-only Context R3.1 delivery drills. Never overwrite evidence."""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dbe.context_demo import fixture
from dbe.context_flow import run, simulate
from dbe.context_profiles import PROFILES
from dbe.context_receipts import dispatch_local, enqueue_local, reconcile_local
from dbe.context_store import ContextStore
from dbe.context_types import Demo, Preview
from dbe.merchant_portal import merchant_router
from dbe.r3_contract import VERSION, Permit
from dbe.store import Conflict, Store, required

Row = dict[str, Any]


def _approve(c: ContextStore) -> Row:
    """Drive the real trial and approval routes, with two synthetic identities."""
    app = FastAPI()
    role = "operator"
    app.include_router(
        merchant_router(c.db, lambda request: (c.tenant_id, role, role), simulate)
    )
    with TestClient(app) as client:

        def post(action: str, **body: Any) -> Row:
            response = client.post("/api/r3/merchant/fitness/" + action, json=body)
            response.raise_for_status()
            return dict(response.json())

        draft = post(
            "draft",
            token="draft",
            purpose=PROFILES["fitness"].purpose,
            allowed=["minutes", "place", "equipment", "format"],
        )
        version = draft["version"]
        trial = post("trial", token="trial", version=version)
        assert trial["candidate"]["n"] == trial["control"]["n"] == 12
        assert post("request", version=version)["status"] == "requested"
        role = "approver"
        approved = post("approve", version=version)
    assert (
        approved["status"] == "approved"
        and required(c.active_policy("fitness"))["version"] == version
    )
    return dict(version=version, status="approved", trial_pairs=trial["candidate"]["n"])


def _queue(c: ContextStore, task_id: str, x: Preview) -> tuple[Permit, str]:
    result = run(x, tenant=c.tenant_id, task_id=task_id, event_id=x.task.at, storage=c)
    p = result.permit
    assert result.internal["status"] == "ready" and p
    assert p.binding.policy_version == required(c.active_policy("fitness"))["version"]
    ident = enqueue_local(c, p, x.recheck_at, x.updates)
    assert c.delivery(ident)["status"] == "queued"
    return p, ident


def _trace(c: ContextStore, p: Permit, ident: str, expected_effects: int) -> Row:
    d = c.delivery(ident)
    b = p.binding
    events = c.events(b.task_id, b.revision)
    with c.db.transaction(c.tenant_id) as tx:
        effects = required(
            tx.one(
                "SELECT count(*) AS n FROM r3_local WHERE tenant=? AND delivery_id=?",
                tx.tenant,
                ident,
            )
        )["n"]
        receipts = tx.all(
            "SELECT status FROM r3_receipts WHERE tenant=? AND delivery_id=? ORDER BY recorded_at",
            tx.tenant,
            ident,
        )
    statuses = [r["status"] for r in receipts]
    assert (
        effects
        == expected_effects
        == sum(e["stage"] == "R" and e["status"] == "received" for e in events)
    )
    assert statuses == (["received", "succeeded"] if effects else [])
    assert d["status"] == ("succeeded" if effects else "invalidated")
    assert d["invalidated"] == (not effects)
    decisions = [
        e["status"]
        for e in events
        if e["stage"] == "P" and e["status"] != "invalidated"
    ]
    assert decisions == ["ready"]
    return dict(
        trace_id=b.trace_id,
        revision=b.revision,
        policy_version=b.policy_version,
        decision_status=decisions[0],
        delivery_id=ident,
        delivery_status=d["status"],
        reason=d["reason"],
        attempts=d["attempts"],
        receipt_statuses=statuses,
        side_effect_count=effects,
        events=[
            {k: event[k] for k in ("stage", "status", "reason", "elapsed_ms")}
            for event in events
        ],
    )


def _recover(path: Path, tenant: str, did: str) -> None:
    """A fresh interpreter has only the durable database and the delivery reference."""
    reopened = Store(str(path))
    reopened.migrate()
    restored = ContextStore(reopened, tenant)
    assert restored.delivery(did)["status"] == "unknown"
    assert not restored.claim(did, "next")
    assert reconcile_local(restored, did)["status"] == "succeeded"


def exercise(path: Path) -> Row:
    db = Store(str(path))
    db.migrate()
    c = ContextStore(db, "local")
    policy = _approve(c)
    base = fixture(Demo(variant="base"))
    normal, did = _queue(c, "normal", base)
    assert dispatch_local(c, normal, did, base.recheck_at, [])["status"] == "succeeded"
    assert reconcile_local(c, did)["status"] == "succeeded"
    traces = [dict(case="approved_delivery", deliveries=[_trace(c, normal, did, 1)])]

    denied, did = _queue(c, "denied", base)
    revoke = fixture(Demo(variant="base", revoke_before_delivery=True))
    try:
        dispatch_local(c, denied, did, revoke.recheck_at, revoke.updates)
    except Conflict:
        assert c.delivery(did)["reason"] == "revoked"
    else:
        raise AssertionError("revoked delivery escaped the final check")
    assert required(c.current("denied"))["status"] == "blocked"
    traces.append(
        dict(case="revoked_after_queue", deliveries=[_trace(c, denied, did, 0)])
    )

    old, first = _queue(c, "corrected", base)
    update = fixture(Demo(variant="update"))
    new, second = _queue(c, "corrected", update)
    assert old.projection["minutes"] == "45" and new.projection["minutes"] == "20"
    assert first != second and old.binding.revision + 1 == new.binding.revision
    assert (
        dispatch_local(c, new, second, update.recheck_at, [])["status"] == "succeeded"
    )
    assert dispatch_local(c, old, first, update.recheck_at, [])["invalidated"]
    assert c.delivery(first)["reason"] == "superseded"
    traces.append(
        dict(
            case="late_after_correction",
            deliveries=[_trace(c, old, first, 0), _trace(c, new, second, 1)],
        )
    )

    missing, did = _queue(c, "recovery", base)
    lost = dispatch_local(c, missing, did, base.recheck_at, [], lose_receipt=True)
    assert lost["status"] == "unknown" and c.local_received(did)
    worker = mp.get_context("spawn").Process(
        target=_recover, args=(path, c.tenant_id, did)
    )
    worker.start()
    try:
        worker.join(timeout=20)
        assert worker.exitcode == 0
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
    restored = ContextStore(Store(str(path)), c.tenant_id)
    assert restored.delivery(did)["status"] == "succeeded"
    assert dispatch_local(restored, missing, did, base.recheck_at, [])["attempts"] == 1
    assert reconcile_local(restored, did)["status"] == "succeeded"
    traces.append(
        dict(
            case="unknown_then_reopen",
            before_reopen=lost["status"],
            recovery="new_process",
            deliveries=[_trace(restored, missing, did, 1)],
        )
    )
    return dict(version=VERSION, mode="local_synthetic", policy=policy, traces=traces)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    out = parser.parse_args().out
    if out.exists() or out.suffix.lower() != ".json":
        parser.error("provide a new .json path")
    if not __debug__:
        parser.error("assertions must be enabled")
    with TemporaryDirectory() as tmp:
        result = exercise(Path(tmp) / "pilot.sqlite")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    deliveries = [d for trace in result["traces"] for d in trace["deliveries"]]
    print(
        f"{len(result['traces'])} local drills passed, {len(deliveries)} deliveries, {sum(d['side_effect_count'] for d in deliveries)} receiver effects"
    )


if __name__ == "__main__":
    main()
