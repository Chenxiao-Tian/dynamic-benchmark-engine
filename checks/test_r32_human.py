"""Synthetic form mechanics only. Programmatic test labels are not human reviews."""

import json
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from probes.r32_human import _judgment, assess, prepare

Row = dict[str, Any]


def write(p: Path, data: Row) -> str:
    p.write_text(json.dumps(data), encoding="utf-8")
    return sha256(p.read_bytes()).hexdigest()


def fill(p: Path, alias: str, trigger: str = "clarify") -> Row:
    f = json.loads(p.read_text())
    f["reviewer"] = {"alias": alias, "independent": True, "prior_exposure": False}
    for item in f["items"].values():
        item["answer"] = dict(
            trigger=trigger,
            required=[],
            preferred=[],
            forbidden=[],
            facts={},
            note="test-only",
        )
    write(p, f)
    return f


@pytest.fixture
def batch(tmp_path: Path) -> Row:
    root = tmp_path / "run"
    anchor = prepare(root)["anchor"]
    return dict(
        plan_path=root / "plan.private.json",
        anchor=anchor,
        a=root / "A.json",
        b=root / "B.json",
    )


def test_blank_is_incomplete_and_blind(tmp_path: Path, batch: Row) -> None:
    a = json.loads(batch["a"].read_text())
    b = json.loads(batch["b"].read_text())
    assert not a["items"].keys() & b["items"].keys()
    assert len({i["packet"]["scene"] for i in a["items"].values()}) == 5
    assert "size=41" not in str(a) and "撤销授权" in str(a)
    for k in (
        "reference",
        "trace_id",
        "principal",
        "recipient",
        "score",
        "plan_id",
        "tenant_id",
        "winner",
        "solution",
    ):
        assert k not in str(a)
    report = assess(tmp_path / "blank", **batch)
    assert report["status"] == "incomplete" and report["pair_completion"] == 0
    assert report["exact"] == {"matches": 0, "n": 0, "rate": None}
    assert report["verified_human_reviews"] == 0 and not report["production_approved"]
    assert not (tmp_path / "blank/C.json").exists()


def test_arbitration_is_blind_distinct_and_bound_to_originals(
    tmp_path: Path, batch: Row
) -> None:
    a = fill(batch["a"], "slotAlpha")
    b = fill(batch["b"], "slotBeta")
    next(iter(b["items"].values()))["answer"]["trigger"] = "unresolved"
    write(batch["b"], b)
    report = assess(tmp_path / "pair", **batch)
    assert report["status"] == "arbitration_pending" and report["disputed"] == 1
    assert report["exact"]["matches"] == 6 and report["agreement"]["trigger"]["n"] == 7
    c = tmp_path / "pair/C.json"
    assert len(json.loads(c.read_text())["items"]) == 1
    assert "slotAlpha" not in c.read_text() and "test-only" not in c.read_text()
    fill(c, "SLOTALPHA")
    with pytest.raises(ValueError):
        assess(tmp_path / "same", arbiter=c, **batch)
    fill(c, "third", "unresolved")
    assert assess(tmp_path / "open", arbiter=c, **batch)["status"] == "unresolved"
    fill(c, "third")
    complete = assess(tmp_path / "done", arbiter=c, **batch)
    assert complete["resolved"] == 7 and complete["status"] == "submitted_unverified"
    assert not complete["identity_proven"] and complete["verified_human_reviews"] == 0
    next(iter(a["items"].values()))["answer"]["note"] = "new"
    write(batch["a"], a)
    with pytest.raises(ValueError):
        assess(tmp_path / "drift", arbiter=c, **batch)


def test_both_unclear_still_need_arbitration(tmp_path: Path, batch: Row) -> None:
    fill(batch["a"], "test1", "unresolved")
    fill(batch["b"], "test2", "unresolved")
    report = assess(tmp_path / "pair", **batch)
    assert (
        report["exact"]["rate"] == 1
        and report["disputed"] == 7
        and report["resolved"] == 0
    )


@pytest.mark.parametrize(
    "kind", ["prior_exposure", "same_id", "copied", "partial", "materials"]
)
def test_bad_assignments_or_partial(tmp_path: Path, batch: Row, kind: str) -> None:
    a = fill(batch["a"], "test1")
    b = fill(batch["b"], "test2")
    if kind == "prior_exposure":
        b["reviewer"]["prior_exposure"] = True
    elif kind == "same_id":
        b["reviewer"]["alias"] = "TEST1"
    elif kind == "copied":
        b = a
    elif kind == "materials":
        next(iter(b["items"].values()))["packet"]["brief"] = "changed"
    else:
        next(iter(b["items"].values()))["answer"]["required"] = None
        write(batch["b"], b)
        report = assess(tmp_path / "partial", **batch)
        assert report["pair_completion"] == 6 / 7 and report["status"] == "incomplete"
        return
    write(batch["b"], b)
    with pytest.raises(ValueError):
        assess(tmp_path / "invalid", **batch)


def test_priorities_and_fact_references() -> None:
    p = {"fields": {"x": "test", "y": "test"}, "records": [{"ref": "R1"}]}
    j: Row = dict(
        trigger="stop",
        required=["x"],
        preferred=["y"],
        forbidden=["x"],
        note="test",
        facts=dict(
            x=dict(status="withheld", value=None, evidence=["R1"]),
            y=dict(status="missing", value=None, evidence=[]),
        ),
    )
    assert _judgment(j, p)
    j["facts"]["x"]["value"] = "old"
    with pytest.raises(ValueError):
        _judgment(j, p)
    j["facts"]["x"]["value"] = None
    j["facts"]["y"] = dict(status="known", value="value", evidence=["R2"])
    with pytest.raises(ValueError):
        _judgment(j, p)
    j["facts"]["y"]["evidence"] = ["R1", "R1"]
    with pytest.raises(ValueError):
        _judgment(j, p)


def test_pinned_signatures_identity_state_and_no_human_claim(
    tmp_path: Path, batch: Row
) -> None:
    now = int(time.time())
    roster = tmp_path / "registry.json"
    reg = {}
    for slot in "AB":
        path = batch[slot.lower()]
        fill(path, "test" + slot)
        # Disposable cryptographic test material, never a human identity.
        key = Ed25519PrivateKey.generate()
        reg[slot] = dict(
            subject="subject" + slot,
            active=True,
            not_before=now - 10,
            expires_at=now + 100,
            public_key=key.public_key().public_bytes_raw().hex(),
            signature=key.sign(sha256(path.read_bytes()).digest()).hex(),
        )
    with pytest.raises(ValueError):
        assess(tmp_path / "ineligible", require_signatures=True, **batch)
    for change in (
        {"active": False},
        {"expires_at": now},
        {"subject": "subjecta"},
        {"public_key": reg["A"]["public_key"]},
    ):
        anchor = write(roster, {**reg, "B": {**reg["B"], **change}})
        with pytest.raises(ValueError):
            assess(tmp_path / "bad", roster=roster, roster_anchor=anchor, **batch)
    anchor = write(roster, reg)
    report = assess(
        tmp_path / "signed",
        roster=roster,
        roster_anchor=anchor,
        require_signatures=True,
        **batch,
    )
    assert report["signatures_checked"] == 2 and not report["identity_proven"]
    assert report["verified_human_reviews"] == 0 and not report["production_approved"]
    batch["a"].write_text(batch["a"].read_text() + " ")
    with pytest.raises(InvalidSignature):
        assess(tmp_path / "bad", roster=roster, roster_anchor=anchor, **batch)
