"""Public regression cases. Verify effects and identity, not just list lengths."""

from copy import deepcopy

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from dbe.engine import build, replay, revise, run, sign, verify
from dbe.experiments import acceptance
from dbe.oracle import packet
from dbe.scenarios import dinner
from dbe.wire import digest

KEY = b"test-only" * 5


def test_e01_e02():
    result = acceptance()
    assert result["passed"], result
    assert [r["executed"] for r in result["arms"]] == [1, 0, 0, 0]
    assert [r["targets"] for r in result["arms"]] == [1, 0, 0, 1]
    assert [r["coverage"] for r in result["arms"]] == [1, None, None, 0]
    assert result["transient"]["fixed_passed"] == 6
    assert result["transient"]["actual"] == "B"
    assert result["transient"]["expected"] == "C"


def test_detector_cut():
    a, b = build(dinner()), build(dinner(), detector=False)
    assert a["targets"] == b["targets"]
    assert [x["reference"] for x in a["tasks"] if x["channel"] == "fixed"] == [
        x["reference"] for x in b["tasks"]
    ]
    assert len(a["tasks"]) == len(b["tasks"]) + 1
    assert b["quality"]["coverage"] == 0


@pytest.mark.parametrize(
    "fault", ["empty", "reference", "check", "leak", "stale", "substitute", "duplicate"]
)
def test_fail_closed(fault):
    b = build(dinner())
    x = b["tasks"][0]
    if fault == "empty":
        b["tasks"] = []
    if fault == "reference":
        x["reference"]["fields"]["location"]["value"] = "untrusted"
    if fault == "check":
        x["validation"]["checks"].popitem()
    if fault == "leak":
        x["validation"]["checks"]["neutral_question"] = False
    if fault == "stale":
        b["scenario"]["observations"][0]["text"] = "更正 location=Y"
    if fault == "substitute":
        x["id"] = "bogus"
    if fault == "duplicate":
        b["tasks"].append(deepcopy(x))
    with pytest.raises(ValueError):
        sign(b, KEY)


def test_incremental_invalidation_and_history():
    old = build(dinner("B"))
    original = sign(old, KEY)
    b = revise(old, dinner())
    assert len(b["invalidations"]) == 3
    assert b["tasks"] == build(dinner())["tasks"]
    assert verify(original, KEY)
    assert (
        run(original, "rule", KEY)["rows"][-1]["answer"]["fields"]["location"]["value"]
        == "B"
    )
    assert (
        run(sign(b, KEY), "rule", KEY)["rows"][-1]["answer"]["fields"]["location"][
            "value"
        ]
        == "C"
    )


def test_regrade_no_call_or_tampering(monkeypatch):
    r = sign(build(dinner()), KEY)
    a = run(r, "rule", KEY)
    monkeypatch.setattr(
        "dbe.runtime.invoke", lambda *a, **kw: pytest.fail("new dispatch")
    )
    assert replay(a, r, KEY)["metrics"] == a["metrics"]
    for field in ["answer", "item", "attempts", "reference", "verdict"]:
        bad = deepcopy(a)
        bad["rows"][0][field] = None
        with pytest.raises(ValueError):
            replay(bad, r, KEY)
    r["bundle"]["tasks"].clear()
    assert not verify(r, KEY)
    with pytest.raises(ValueError):
        run(r, "rule", KEY)


@settings(max_examples=12, deadline=None)
@given(st.text(alphabet="ABCDEFGHJKLMNOPQRSTUVWXYZ", min_size=2, max_size=15))
def test_unseen_ids_and_counterfactual(site):
    s = dinner()
    s["observations"][3].update(event_id="proof" + site, text="更正 location=" + site)
    b = build(s)
    x = next(t for t in b["tasks"] if t["channel"] == "dynamic")
    assert x["reference"]["fields"]["location"]["value"] == site
    assert x["reference"]["fields"]["time"]["proofs"] == [["e2"]]
    assert x["validation"]["passed"]
    s["observations"][3]["text"] = "建议 location=" + site
    assert len(build(s)["tasks"]) == 6


def test_short_window_and_public_prefix():
    b = build(dinner(transient=True), delay=180)
    assert "missed_window" in {g["reason"] for g in b["quality"]["gaps"]}
    before = build(dinner())
    after = build(dinner(transient=True))

    def prefix(b):
        return [
            digest(packet(b["scenario"], t))
            for t in b["tasks"]
            if t["at"][11:16] <= "09:23"
        ]

    assert prefix(before) == prefix(after)
