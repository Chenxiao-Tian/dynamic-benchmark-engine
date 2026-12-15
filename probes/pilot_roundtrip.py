"""Five synthetic scenarios with local approvals, mobile receipts and late withdrawals.

This probe creates fresh test databases. It never contacts a business service.
Run with python -m probes.pilot_roundtrip --out /path/to/a/new.json.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi.testclient import TestClient
from httpx import Response

from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_receipts import dispatch_local, enqueue_local
from dbe.context_store import ContextStore
from dbe.context_types import Demo, Variant
from dbe.local_pilot import create_app
from dbe.r3_contract import VERSION, Permit
from dbe.store import Conflict, Store, required

Row = dict[str, Any]
SCENES: tuple[SceneName, ...] = ("breakfast", "ride", "fitness", "shopping", "meeting")
VARIANTS: tuple[Variant, ...] = (
    "base",
    "update",
    "switch",
    "revoke",
    "expired",
    "noise",
)
CONTROLS = {
    "operator": ("/merchant", ("scene", "content", "confirm")),
    "approver": ("/merchant", ("scene", "content", "confirm")),
    "reviewer": ("/review", ("scene", "variant", "count", "late", "run", "result")),
    "consumer": ("/consumer", ("scene", "variant", "send", "message", "retry")),
}
POLICY_KEYS = set("allowed status version base_version created_at rollback_of".split())
SUMMARY_KEYS = {"n", "suppressed", "counts", "mean_ms", "unassessed"}
DASHBOARD_KEYS = set(
    "tenant role scene scenes purpose purpose_name labels variants active policies summary".split()
)
SENSITIVE = (
    "trace_id plan_id candidate_id reference evidence snapshot_id task_id decision_id delivery_id observations projection packages papers principal proofs grant_version demo01".split()
    + ["公司前台", "商场北门", "弹力带", "宽楦", "会议室 A"]
)


def _login(client: TestClient, role: str) -> None:
    route, controls = CONTROLS[role]
    entry = client.post(
        "/session", data={"tenant": "demo", "role": role}, follow_redirects=False
    )
    assert entry.status_code == 303 and entry.headers["location"] == route
    page = client.get(route)
    page.raise_for_status()
    assert all(f'id="{key}"' in page.text for key in controls)
    if role == "consumer":
        assert all(f'value="{key}"' in page.text for key in (*SCENES, *VARIANTS))
        assert client.get("/api/r3/catalog").status_code == 403
    if role != "reviewer":
        assert client.get("/review").status_code == 403


def _project(response: Response, keys: set[str]) -> Row:
    response.raise_for_status()
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert isinstance(body, dict) and set(body) == keys
    text = json.dumps(body, ensure_ascii=False)
    assert not any(name in text for name in SENSITIVE)
    return body


def _approve(client: TestClient, scene: SceneName) -> str:
    route = "/api/r3/merchant/" + scene
    _login(client, "operator")
    draft = _project(
        client.post(
            route + "/draft",
            json=dict(
                token="draft-" + scene,
                purpose=PROFILES[scene].purpose,
                allowed=list(PROFILES[scene].labels),
            ),
        ),
        POLICY_KEYS,
    )
    assert draft["status"] == "draft"
    v = {"version": draft["version"]}
    trial = _project(
        client.post(route + "/trial", json=dict(token="trial-" + scene, **v)),
        {"version", "base_version", "control", "candidate"},
    )
    assert trial["version"] == v["version"] and trial["base_version"] == "default"
    for arm in ("candidate", "control"):
        group = trial[arm]
        assert set(group) == (SUMMARY_KEYS - {"suppressed"}) | {"complete", "missing"}
        assert group["n"] == group["unassessed"] == 12
        assert group["complete"] == 3 and group["missing"] == 0
        assert group["counts"] == dict(
            ready=3, blocked=4, abstain=4, clarify=0, unchanged=1
        )
    assert (
        _project(client.post(route + "/request", json=v), POLICY_KEYS)["status"]
        == "requested"
    )
    assert client.post(route + "/approve", json=v).status_code == 403
    _login(client, "approver")
    approved = _project(client.post(route + "/approve", json=v), POLICY_KEYS)
    assert approved["status"] == "approved" and approved["version"] == v["version"]
    return str(v["version"])


def _display(client: TestClient, scene: SceneName, version: str) -> Row:
    dashboard = _project(client.get("/api/r3/merchant/" + scene), DASHBOARD_KEYS)
    assert dashboard["active"] == version and dashboard["scene"] == scene
    assert len(dashboard["policies"]) == 1
    assert set(dashboard["policies"][0]) == POLICY_KEYS | {"trial"}
    assert dashboard["policies"][0]["trial"]["version"] == version
    assert dashboard["role"] == "operator" and dashboard["tenant"] == "demo"
    assert dashboard["labels"] == PROFILES[scene].labels
    assert dashboard["scenes"] == {s: PROFILES[s].title for s in SCENES}
    summary = dashboard["summary"]
    assert set(summary) == SUMMARY_KEYS and summary["suppressed"] is False
    assert summary["n"] == 5 and summary["unassessed"] == 2
    assert summary["counts"] == dict(
        ready=3, abstain=2, blocked=0, clarify=0, unchanged=0
    )
    return {k: summary[k] for k in ("n", "counts", "unassessed")}


def _effects(db: ContextStore) -> Row:
    with db.db.transaction(db.tenant_id) as tx:
        return {
            key: required(
                tx.one(f"SELECT count(*) AS n FROM {table} WHERE tenant=?", tx.tenant)
            )["n"]
            for key, table in {
                "revisions": "r3_tasks",
                "outbox": "r3_outbox",
                "effects": "r3_local",
                "receipts": "r3_receipts",
            }.items()
        }


def _verify_mobile(
    client: TestClient, db: ContextStore, versions: dict[SceneName, str]
) -> Row:
    _login(client, "consumer")
    assert not any(_effects(db).values())
    for scene in SCENES:
        assert client.get("/api/r3/merchant/" + scene).status_code == 403
        for variant in VARIANTS:
            before = _effects(db)
            response = client.post(
                "/api/r3/consume",
                json=dict(scene=scene, variant=variant, token=f"{scene}-{variant}"),
            )
            message = _project(response, {"message"})["message"]
            assert type(message) is str and 0 < len(message) < 80
            sent = int(variant in ("base", "switch", "update"))
            if sent:
                assert message.startswith("已按") or message.startswith("已更新")
                if scene == "fitness" and variant != "switch":
                    assert ("45 分钟" if variant == "base" else "20 分钟") in message
            elif variant == "noise":
                assert "没有变化" in message
            else:
                assert "暂时没有" in message
            after = _effects(db)
            assert {k: after[k] - before[k] for k in after} == dict(
                revisions=int(variant != "noise"),
                outbox=sent,
                effects=sent,
                receipts=2 * sent,
            )
    _login(client, "operator")
    summaries = {s: _display(client, s, versions[s]) for s in SCENES}
    with db.db.transaction(db.tenant_id) as tx:
        records = tx.all(
            """SELECT t.scene,t.policy_version,t.trace_id,o.status AS state,
        (SELECT count(*) FROM r3_local l WHERE l.tenant=o.tenant AND l.delivery_id=o.delivery_id) AS n,
        (SELECT count(DISTINCT status) FROM r3_receipts r WHERE r.tenant=o.tenant AND r.delivery_id=o.delivery_id AND r.status IN ('received','succeeded')) AS proofs
        FROM r3_tasks t LEFT JOIN r3_outbox o USING(tenant,task_id,revision) WHERE t.tenant=?""",
            tx.tenant,
        )
    assert len({r["trace_id"] for r in records}) == len(records) == 25
    assert all(r["policy_version"] == versions[r["scene"]] for r in records)
    assert all(
        (r["state"], r["n"], r["proofs"]) in {(None, 0, 0), ("succeeded", 1, 2)}
        for r in records
    )
    assert Counter(r["scene"] for r in records if r["n"]) == Counter(
        {s: 3 for s in SCENES}
    )
    totals = _effects(db)
    assert totals == dict(revisions=25, outbox=15, effects=15, receipts=30)
    return dict(
        requests=30,
        unchanged_without_revision=5,
        merchant_summaries=summaries,
        consumer_response_keys=["message"],
        **totals,
    )


def _withdrawals(db: ContextStore, versions: dict[SceneName, str]) -> Row:
    assert not any(_effects(db).values())
    reasons: Counter[str] = Counter()
    for scene in SCENES:
        for variant in VARIANTS:
            sample = fixture(
                Demo(scene=scene, variant=variant, count=1, revoke_before_delivery=True)
            )
            name = f"late-{scene}-{variant}"
            outcome = run(
                sample, tenant=db.tenant_id, task_id=name, event_id="start", storage=db
            )
            current = required(db.current(name))
            assert outcome.permit is None and not outcome.internal["preview"]
            assert outcome.internal["status"] == current["status"] == "blocked"
            assert (
                outcome.internal["policy_version"]
                == current["policy_version"]
                == versions[scene]
            )
            assert outcome.internal["trace_id"] == current["trace_id"]
            reasons[current["reason"]] += 1
    totals = _effects(db)
    assert totals == dict(revisions=30, outbox=0, effects=0, receipts=0)
    assert reasons == {"revoked": 30}
    return dict(requests=30, blocked=30, by_reason=dict(reasons), **totals)


def _collision(db: ContextStore, approved: str) -> Row:
    task = "fitness-sequential"

    def queue(variant: Variant, expected: str) -> tuple[Permit, str]:
        sample = fixture(Demo(scene="fitness", variant=variant, count=1))
        outcome = run(
            sample, tenant=db.tenant_id, task_id=task, event_id=variant, storage=db
        )
        p = outcome.permit
        assert (
            p
            and p.projection["minutes"] == expected
            and p.binding.policy_version == approved
        )
        did = enqueue_local(db, p, sample.recheck_at, [])
        assert db.delivery(did)["status"] == "queued"
        return p, did

    before = _effects(db)
    old, first = queue("base", "45")
    new, second = queue("update", "20")
    assert first != second and old.binding.revision + 1 == new.binding.revision
    revoked = fixture(
        Demo(scene="fitness", variant="update", count=1, revoke_before_delivery=True)
    )
    late = dispatch_local(db, old, first, new.task.at, [])
    assert late["invalidated"] and late["reason"] == "superseded"
    assert db.delivery(second)["status"] == "queued"
    try:
        dispatch_local(db, new, second, revoked.recheck_at, revoked.updates)
    except Conflict:
        assert db.delivery(second)["reason"] == "revoked"
    else:
        raise AssertionError("late withdrawal did not stop dispatch")
    assert _effects(db) == {
        **before,
        "revisions": before["revisions"] + 2,
        "outbox": before["outbox"] + 2,
    }
    trail = []
    for permit, did in ((old, first), (new, second)):
        d = db.delivery(did)
        assert (
            d["invalidated"]
            and d["status"] == "invalidated"
            and not db.local_received(did)
        )
        events = db.events(task, permit.binding.revision)
        assert not any(r["stage"] == "R" or r["status"] == "dispatched" for r in events)
        trail.append(
            dict(
                revision=d["revision"],
                delivery=d["status"],
                reason=d["reason"],
                effects=0,
                events=[(e["stage"], e["status"]) for e in events],
            )
        )
    return dict(
        flow="queue_45_then_queue_20_then_late_45_then_revoke_20",
        deliveries=trail,
        effects=0,
        receipts=0,
    )


def exercise(root: Path) -> Row:
    primary = root / "pilot.sqlite"
    copy = root / "replay.sqlite"
    with TestClient(create_app(str(primary), allow_local=True)) as client:
        versions = {scene: _approve(client, scene) for scene in SCENES}
        assert all(v != "default" for v in versions.values())
        _login(client, "reviewer")
        catalog = client.get("/api/r3/catalog").json()
        assert {v["id"] for v in catalog["scenes"]} == set(SCENES)
        assert all(
            {i["id"] for i in v["variants"]} == set(VARIANTS) for v in catalog["scenes"]
        )
        # Clone approved state before any user task. Internal trials cannot
        # inflate merchant counters or alter decisions in the working instance.
        with (
            closing(sqlite3.connect(primary)) as src,
            closing(sqlite3.connect(copy)) as dst,
        ):
            src.backup(dst)
        mobile = ContextStore(Store(str(primary)), "demo")
        replay = ContextStore(Store(str(copy)), "demo")
        assert all(
            required(replay.active_policy(scene))["version"] == version
            for scene, version in versions.items()
        )
        consumer = _verify_mobile(client, mobile, versions)
        withdrawn = _withdrawals(replay, versions)
        collision = _collision(replay, versions["fitness"])
        assert _effects(mobile) == dict(
            revisions=25, outbox=15, effects=15, receipts=30
        )
        assert consumer["merchant_summaries"] == {
            scene: _display(client, scene, versions[scene]) for scene in SCENES
        }
    return dict(
        ok=True,
        mode="synthetic_local_only",
        version=VERSION,
        scenes=list(SCENES),
        variants=list(VARIANTS),
        approval=dict(
            approved=5,
            trial_pairs=60,
            independent_role=True,
            operator_approval_rejected=5,
        ),
        controls_checked={
            role: list(selectors) for role, (_, selectors) in CONTROLS.items()
        },
        business_outcomes="not_measured",
        replay_uses_approved_snapshot=True,
        mobile=consumer,
        isolated_late_withdrawal=withdrawn,
        combined_race=collision,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    path = parser.parse_args().out
    if path.suffix.lower() != ".json" or path.exists() or not __debug__:
        parser.error("requires enabled assertions and a new .json file")
    with TemporaryDirectory() as folder:
        report = exercise(Path(folder))
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(data + "\n")
    print(data)


if __name__ == "__main__":
    main()
