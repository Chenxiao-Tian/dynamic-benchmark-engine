"""Adversarial review probes authored against ports, independent of their implementers."""

import json
import secrets
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from dbe import detect, oracle, runtime
from dbe.engine import build, replay, revise, run, sign, verify
from dbe.metrics import quality
from dbe.scenarios import dinner, generate
from dbe.store import Conflict, LeaseLost, Store
from dbe.worker import process

JSON = dict[str, Any]


@pytest.mark.parametrize(
    "field,mutation",
    [
        ("after", {"location": "incorrect"}),
        ("before", {"location": "incorrect"}),
        ("after_status", {"location": "withheld"}),
        ("entity", "another"),
    ],
)
def test_matching_wrong_assertions_never_earns_recall(field, mutation):
    bundle = build(dinner())
    count = bundle["quality"]["true_positive"]
    change = next(c for c in bundle["changes"] if c["delivery"] == "d4")
    # The detector still got the clock, delivery ID, field names and source right.
    if isinstance(mutation, dict):
        change[field].update(mutation)
    else:
        change[field] = mutation
    report = quality(bundle)
    assert report["true_positive"] == count - 1
    assert report["positive"] == bundle["quality"]["positive"]
    assert report["false_positive"] == 1
    assert report["coverage"] == 0


@pytest.mark.parametrize("strategy", ["dynamic", "coverage"])
@pytest.mark.parametrize("entity", ["dinner", "unrelated"])
def test_hidden_twin_cannot_add_a_timing_signal(strategy, entity):
    baseline = dinner()
    twin = deepcopy(baseline)
    at = "2026-12-08T09:13:00+08:00"
    twin["observations"].append(
        {
            **twin["observations"][0],
            "id": "hidden77",
            "event_id": "proof77",
            "text": "确认 location=CANARY-PRIVATE",
            "access": ["another/team/private"],
            "entity": entity,
            "observed_at": at,
            "available_at": at,
        }
    )

    def public_probes(s: JSON):
        bundle = build(s, strategy, channels=["negative"])
        return [(t["at"], oracle.packet(s, t)) for t in bundle["tasks"]]

    assert public_probes(twin) == public_probes(baseline)


def test_detector_never_inherits_the_reference_or_vice_versa(monkeypatch):
    s = generate("dinner", 99183)
    before = build(s)
    opaque_records = deepcopy(before["targets"])
    for target in opaque_records:
        target["positive"] = False
        target["after"] = {}
    with monkeypatch.context() as patch:
        patch.setattr(oracle, "targets", lambda _: opaque_records)
        altered = build(s)
        assert altered["tasks"] == before["tasks"]
        assert altered["changes"] == before["changes"]
    with monkeypatch.context() as patch:
        patch.setattr(detect, "detect", lambda *_: [])
        altered = build(s)
        assert altered["targets"] == before["targets"]
        assert [t["reference"] for t in before["tasks"] if t["channel"] == "fixed"] == [
            t["reference"] for t in altered["tasks"]
        ]


@pytest.mark.parametrize("mode", ["snapshot", "push", "pull"])
def test_revocation_no_cached_payload_on_any_delivery_mode(mode, monkeypatch):
    s = generate("authorization", 0)
    tagged = "SYNTHETIC-NUMBER-449"
    for event in s["observations"]:
        if event["event_id"] == "e1":
            event["text"] = "确认 number=" + tagged
    key = secrets.token_bytes(32)
    release = sign(build(s), key)
    events: list[JSON] = []
    invoke = runtime.invoke

    def capture(name, packet, **options):
        events.append(deepcopy(packet))
        return invoke(name, packet, **options)

    monkeypatch.setattr(runtime, "invoke", capture)
    result = run(release, "rule", key, mode=mode)
    assert len(events) == len(result["rows"])
    assert all(x["verdict"]["passed"] for x in result["rows"])
    known = refused = 0
    for event, row in zip(events, result["rows"], strict=True):
        # Determine authorization from the hand-authored source windows.
        at = int(event["knowledge_as_of"][14:16])
        if 12 <= at < 22 or 27 <= at < 31:
            assert tagged not in json.dumps(event)
            assert tagged not in json.dumps(row["answer"])
            assert row["answer"]["fields"]["number"] == {
                "status": "withheld",
                "value": None,
                "evidence": [],
            }
            refused += 1
        else:
            assert row["answer"]["fields"]["number"]["value"] == tagged
            known += 1
    assert known and refused


def test_revoked_source_forbids_fresh_dispatch_and_retains_sealed_regrade(
    tmp_path: Path, monkeypatch
):
    store = Store(str(tmp_path / "review.sqlite3"))
    store.migrate()
    key = store.key("first")
    s = generate("authorization", 0)
    release = sign(build(s), key)
    assert not verify(release, store.key("second"))
    rid = release["id"]
    with store.transaction("first", True) as tx:
        tx.publish(release, "dynamic", True)
        job = tx.enqueue(rid, "rule", "rule")
    assert process(store, "first", "node1")
    with store.transaction("first", True) as tx:
        report = tx.job(job["id"])["report"]
        tx.enqueue(rid, "rule", "rule")
        running = tx.claim("node2")
        revised = {**s, "recipient": "outsider"}
        tx.save(revised)
        assert tx.job(running["id"])["status"] == "cancelled"
        with pytest.raises(LeaseLost):
            tx.fence(running)
        with pytest.raises(Conflict):
            tx.enqueue(rid, "rule", "rule")
        with pytest.raises(Conflict):
            tx.transition(rid, True)
        assert tx.audit_valid()
    monkeypatch.setattr(
        runtime, "invoke", lambda *_a, **_kw: pytest.fail("dispatched retired data")
    )
    assert replay(report, release, key) == report
    with store.transaction("second") as tx, pytest.raises(LookupError):
        tx.release(rid)
    updated = revise(release["bundle"], revised)
    assert len(updated["invalidations"]) == len(release["bundle"]["tasks"])
    for task in updated["tasks"]:
        assert "S-901" not in json.dumps(oracle.packet(revised, task))
    assert verify(release, key)


class VersionMachine(RuleBasedStateMachine):
    """Small independent model. Keep only the highest accepted source revision.

    Generated commands are input intent. The model never parses rendered messages,
    never calls the product's ranker, and never sees detector or oracle outputs.
    """

    def __init__(self):
        super().__init__()
        self.s = {
            **dinner("B"),
            "id": "state-machine",
            "fields": ["location"],
            "observations": [],
        }
        self.current: tuple[int, str, str] | None = None
        self.blocked = False
        self.start = datetime.fromisoformat(self.s["fixed"][0])

    def tick(self):
        return (self.start + timedelta(minutes=len(self.s["observations"]))).isoformat()

    def append(self, text: str, version: int, *, actor: str = "owner"):
        seq = len(self.s["observations"]) + 1
        event = {
            "id": f"row{seq}",
            "event_id": f"proof{seq}",
            "entity": "dinner",
            "actor": actor,
            "source": actor,
            "kind": "message",
            "revision": version,
            "text": text,
            "occurred_at": self.tick(),
            "observed_at": self.tick(),
            "available_at": self.tick(),
            "valid_from": self.tick(),
            "valid_to": None,
            "access": ["*"],
        }
        self.s["observations"].append(event)
        return event["event_id"]

    @rule(
        revision=st.integers(min_value=1, max_value=9),
        value=st.sampled_from(["east", "west", "lake"]),
    )
    def confirm(self, revision, value):
        proof = self.append("确认 location=" + value, revision)
        # Later authored version wins ties, an older late version does not.
        if self.current is None or revision >= self.current[0]:
            self.current = (revision, value, proof)

    @rule()
    def suggestion(self):
        self.append("建议 location=wrong", 999, actor="participant")

    @rule(deny=st.booleans())
    def permission(self, deny):
        self.blocked = deny
        self.append(
            ("撤销授权" if deny else "恢复授权") + " location",
            len(self.s["observations"]) + 1,
        )

    @precondition(lambda self: bool(self.s["observations"]))
    @rule()
    def redeliver(self):
        first = self.s["observations"][0]
        self.s["observations"].append(
            {
                **first,
                "id": "dup" + str(len(self.s["observations"])),
                "observed_at": self.tick(),
                "available_at": self.tick(),
            }
        )

    @invariant()
    def compare(self):
        outcome = oracle.reference(self.s, self.tick(), self.tick())["fields"][
            "location"
        ]
        status = "withheld" if self.blocked else "known" if self.current else "unknown"
        value = self.current[1] if self.current and status == "known" else None
        evidence = [self.current[2]] if self.current and status == "known" else []
        assert outcome == {"status": status, "value": value, "proofs": [evidence]}
        changes = detect.detect(self.s)
        if changes:
            assert changes[-1]["after"]["location"] == value
            assert changes[-1]["after_status"]["location"] == status


TestVersionModel = VersionMachine.TestCase
TestVersionModel.settings = settings(
    max_examples=24, stateful_step_count=14, deadline=None, derandomize=True
)


def test_restricted_field_does_not_trigger_a_probe_before_grant():
    original = generate("authorization")
    twin = deepcopy(original)
    at = "2026-12-08T09:15:00+08:00"
    twin["observations"].append(
        {
            **twin["observations"][0],
            "id": "revoked_hidden",
            "event_id": "proof123",
            "text": "确认 number=REVOKED_UNKNOWN",
            "observed_at": at,
            "available_at": at,
            "revision": 421,
        }
    )

    def prefix(s):
        return [
            (t["at"], oracle.packet(s, t))
            for t in build(s, "coverage")["tasks"]
            if t["at"] <= original["fixed"][2]
        ]

    assert prefix(original) == prefix(twin)
