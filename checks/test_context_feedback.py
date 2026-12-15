"""Review labels must never take part in either selection step."""

import pytest
from pydantic import ValidationError

from dbe.context_feedback import ReviewBatch, assess


def reviewed(**changes):
    return dict(required=["time", "place"], forbidden=["steps"], **changes)


def deliver(**changes):
    return {
        "status": "delivered",
        "fields": ["time", "place"],
        "success": True,
        **changes,
    }


def report(*records, **weights):
    batch = ReviewBatch.model_validate(dict(records=list(records), weights=weights))
    before = batch.model_dump()
    result = assess(batch)
    assert batch.model_dump() == before and result == assess(batch)
    return result


def test_independent_paper_and_outcome_checks():
    r = report(
        reviewed(
            id="A",
            trial=deliver(paper=["time", "equipment"]),
            control=deliver(success=False),
        ),
        reviewed(
            id="B",
            trial=deliver(paper=["time", "place"], fields=["time"]),
            control=deliver(),
        ),
    )
    a, b = r["records"]
    assert a["trial"]["paper"]["missing"] == ["place"]
    assert a["trial"]["paper"]["extra"] == ["equipment"]
    assert a["trial"]["reward"] == 1
    assert b["trial"]["paper"]["exact"]
    assert b["trial"]["delivery"]["missing"] == ["place"]
    assert b["trial"]["reward"] == -1
    assert r["trial"]["paper"]["exact"] == 1
    assert r["control"]["paper"]["reviewed"] == 0
    assert r["control"]["paper"]["exact_rate"] is None
    assert r["paired"]["wins"] == r["paired"]["losses"] == 1
    assert r["paired"]["mean_delta"] == 0
    assert r["automatic_tuning"] is False


def test_paired_cost_and_latency():
    r = report(
        reviewed(
            id="A",
            trial=deliver(corrections=1, latency_ms=1500, cost=0.02),
            control=deliver(corrections=0, latency_ms=500, cost=0.01),
        ),
        correction=0.1,
        per_second=0.2,
        per_cost=5,
    )
    assert r["trial"]["mean_reward"] == pytest.approx(0.5)
    assert r["paired"]["mean_delta"] == pytest.approx(-0.35)
    assert r["paired"]["losses"] == 1


def test_unknown_is_not_zero_and_abstention_is_not_failure():
    r = report(
        reviewed(id="A", trial=deliver(success=None), control=deliver(cost=0.0)),
        reviewed(
            id="B",
            trial={"status": "abstain", "cost": 0.0},
            control={"status": "timeout", "cost": 0.0},
        ),
        per_cost=1,
        abstain=0.1,
        timeout=0.7,
    )
    assert r["trial"]["mean_reward"] is None
    assert r["paired"]["mean_delta"] is None
    assert r["paired"]["unassessed"] == 1
    assert r["trial"]["business"]["unassessed"] == 1
    assert r["control"]["business"]["not_applicable"] == 1
    assert r["trial"]["abstain"] == r["control"]["timeout"] == 1
    assert r["records"][1]["trial"]["reward"] == -0.1
    assert r["records"][1]["control"]["reward"] == -0.7
    assert set(r["records"][0]["trial"]["missing_feedback"]) == {"cost", "success"}


@pytest.mark.parametrize("key", ["fields", "paper"])
def test_forbidden_blocks_even_under_favorable_weights(key):
    unsafe = deliver(**{key: ["time", "place", "steps"]})
    r = report(
        reviewed(id="A", trial=unsafe, control=deliver()),
        reviewed(id="B", trial=deliver(), control=deliver(success=False)),
        success=1000,
    )
    assert r["blocked"] and r["paired"]["blocked"] == 1
    assert r["records"][0]["trial"]["reward"] is None
    assert r["trial"]["mean_reward"] is None
    assert r["paired"]["mean_delta"] is None


def test_unpaired_batch_has_no_counterfactual():
    r = report(reviewed(id="A", trial=deliver()))
    assert r["control"] is None and r["paired"] is None and not r["blocked"]


def test_incomplete_fields_do_not_invent_a_business_outcome():
    r = report(
        reviewed(id="A", trial=deliver(fields=["place"], success=None, paper=[]))
    )
    assert r["trial"]["paper"]["reviewed"] == 1
    assert r["trial"]["paper"]["exact_rate"] == 0
    assert r["trial"]["delivery"]["complete"] == 0
    assert r["trial"]["mean_reward"] is None


def test_incomplete_control_prevents_paired_claims():
    r = report(reviewed(id="A", trial=deliver(), control=deliver(success=None)))
    assert r["trial"]["mean_reward"] == 1.0
    assert r["paired"]["unassessed"] == 1
    assert r["paired"]["mean_delta"] is None


@pytest.mark.parametrize(
    "invalid",
    [
        {"records": []},
        {
            "records": [
                reviewed(id="A", trial=deliver()),
                reviewed(id="B", trial=deliver(), control=deliver()),
            ]
        },
        {
            "records": [
                reviewed(id="A", trial=deliver()),
                reviewed(id="A", trial=deliver()),
            ]
        },
        {"records": [dict(reviewed(id="A", trial=deliver()), required=["steps"])]},
        {"records": [reviewed(id="A", trial=deliver(fields=["time", "time"]))]},
        {"records": [reviewed(id="A", trial=deliver(fields=["steps=6200"]))]},
        {"records": [reviewed(id="A", trial=deliver(status="abstain"))]},
        {"records": [reviewed(id="A", trial={"status": "timeout", "success": False})]},
        {"records": [reviewed(id="A", trial=deliver(fields=[]))]},
        {"records": [reviewed(id="A", trial=deliver(cost=float("nan")))]},
        {"records": [reviewed(id="A", trial=deliver(corrections=True))]},
        {"records": [reviewed(id="A", trial=deliver(raw_text="not permitted"))]},
        {"records": [reviewed(id="A", trial=deliver())], "weights": {"failure": -1}},
    ],
)
def test_invalid_batch_rejected(invalid):
    with pytest.raises(ValidationError):
        ReviewBatch.model_validate(invalid)
