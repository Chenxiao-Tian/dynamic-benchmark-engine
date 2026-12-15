from __future__ import annotations

import pytest

from dbe.outcomes33 import Registry, audit
from dbe.wire import digest
from probes.r33_outcomes import blank, demo, fixtures


def test_disappearing_failures_have_bounds():
    d = demo()
    loss = d["selective_loss"]
    assert loss["arms"]["portfolio"]["success_bounds"] == [0.66666667, 1.0]
    assert loss["arms"]["portfolio"]["cost_per_success_micros"] is None
    assert loss["observed_difference_bounds"]["portfolio_minus_single"] == [
        0.0,
        0.33333333,
    ]
    assert d["unobserved"]["arms"]["single"]["success_bounds"] == [0.0, 1.0]
    assert d["complete_example"]["deduplicated"] == 1
    assert d["complete_example"]["receipt_table_complete"]
    assert d["complete_example"]["arms"]["portfolio"]["cost_per_success_micros"] == 300
    assert "observed_incidents" in d["incident"]["issues"]
    assert not d["incident"]["production_approved"]


@pytest.mark.parametrize(
    "name",
    [
        "subject",
        "event",
        "tenant",
        "policy",
        "at",
        "duplicate",
        "registration",
        "recorded",
        "receipt",
        "assignment",
        "incomplete",
    ],
)
def test_pairing_rejected(name):
    p = blank()
    o = fixtures(p)
    with pytest.raises(ValueError):
        if name == "duplicate":
            o.append(o[0].model_copy(update={"corrections": 2}))
        elif name in {"subject", "event", "tenant", "policy", "at"}:
            v = {
                "at": p.closes,
                "subject": p.assignments[1].subject,
                "event": p.assignments[1].event,
            }.get(name, digest("other"))
            setattr(p.assignments[0], name, v)
            Registry.model_validate(p.model_dump())
            pytest.fail("registration should not validate")
        elif name == "incomplete":
            o[1].disposition = "unknown"
        else:
            setattr(
                o[0],
                name,
                {"receipt": o[1].receipt, "recorded": "2026-01-02T15:01:01+08:00"}.get(
                    name, digest("bogus")
                ),
            )
        audit(p, p.anchor(), o)


def test_subject_weighting_and_integrity():
    plan = blank()
    anchor = plan.anchor()
    plan.assignments.pop()
    obs = fixtures(plan)
    with pytest.raises(ValueError):
        audit(plan, anchor, obs)
    assert (
        audit(plan, plan.anchor(), obs)["arms"]["portfolio"]["subject_mean_success"]
        == 0.66666667
    )
    obs[0].success = None
    report = audit(plan, plan.anchor(), obs)
    assert report["arms"]["control"]["subject_mean_success"] is None
    assert "strata_imbalance" in report["issues"]
