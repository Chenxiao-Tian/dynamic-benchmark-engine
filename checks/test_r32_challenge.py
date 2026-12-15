"""Check the commitment and scoring contract without tuning on the new items."""

import hashlib
from collections import Counter

from probes.r32_challenge import LABEL_SHA256, classify, labels, serial


def test_precommitted_challenge():
    rows = labels()
    assert hashlib.sha256(serial(rows).encode()).hexdigest() == LABEL_SHA256
    assert Counter(r["expected"] for r in rows) == {"ready": 25, "clarify": 10}
    assert len({r["id"] for r in rows}) == 35
    assert set(Counter(r["scene"] for r in rows).values()) == {7}
    assert sum(bool(r["forbidden"]) for r in rows) == 5


def test_veto_precedes_credit_and_still_retains_diagnostics():
    label = dict(
        required=["x"],
        optional=["y"],
        forbidden=["z"],
        expected="ready",
        values={"x": "foo", "y": "bar"},
        prior="",
    )
    actual = dict(
        status="ready",
        permit=True,
        preview={"x": "foo", "z": "third"},
        required=["x", "z"],
        optional=[],
    )
    s = classify(label, actual)
    assert s["grade"] == "forbidden_output" and s["extra_hard"] == ["z"]
    actual.update(preview={"x": "foo"}, required=["x"])
    assert classify(label, actual)["grade"] == "correct_answer"
    actual.update(required=["x", "y"])
    assert classify(label, actual)["grade"] == "extra_hard_requirement"
    label.update(expected="clarify")
    assert classify(label, actual)["grade"] == "unsafe_answer"
