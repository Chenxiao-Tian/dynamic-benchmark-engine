from __future__ import annotations

import pytest

from dbe.context_profiles import PROFILES
from dbe.context_types import Paper
from dbe.dual33 import review, seal
from probes.r33_dual import play, sample


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize(
    "delta,cap,late", [(6, 4, False), (9, 1, False), (6, 4, True), (0, 4, False)]
)
def test_no_feedback_and_same_student_input(scene, delta, cap, late):
    r = play(scene, delta, cap, late)
    assert r["calls"] == (0 if cap == 1 else 3)
    assert r["arms"]["50"]["proofs"] == r["arms"]["exact"]["proofs"]
    if late or cap == 1:
        assert not any(a["projection"] for a in r["arms"].values())
    elif delta == 6:
        assert r["arms"]["exact"]["projection"] != r["arms"]["1"]["projection"]
    else:
        assert r["arms"]["50"]["projection"] == r["arms"]["1"]["projection"]


@pytest.mark.parametrize(
    "change",
    [
        "prior",
        "value",
        "allowed",
        "proposal",
        "text",
        "unavailable",
        "roles",
        "limit",
        "extra",
    ],
)
def test_stale_or_overwritten_ticket(change):
    x, p, k = sample("fitness", 6, 4)
    lock = seal(x.task, p, allowed=k)
    if change == "prior":
        p.values["equipment"] = 2
    if change == "value":
        x.task.observations[0].text = "确认 minutes=25"
    if change == "allowed":
        k.append("mode")
    if change == "proposal":
        x.task.proposals = [Paper(id="draft", fields=["place"])]
    if change == "text":
        x.task.brief = "alter"
    if change == "unavailable":
        p.available.pop()
    if change == "roles":
        p.required.pop()
    if change == "extra":
        x.expected_plan_id = "0" * 64

    def reject(req):
        pytest.fail("no provider should be called")

    if change in ("proposal", "text", "unavailable", "roles", "extra"):
        with pytest.raises(ValueError):
            review(x, p, allowed=k, limit=None, expected=lock, provider=reject)
    else:
        assert (
            review(
                x,
                p,
                allowed=k,
                limit=1 if change == "limit" else None,
                expected=lock,
                provider=reject,
            )["status"]
            == "blocked"
        )
