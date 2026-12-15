"""Offline portfolio selection invariants, reference checks and cap counterexample."""

import random
from itertools import combinations

import pytest
from pydantic import ValidationError

from dbe.context_profiles import PROFILES
from dbe.portfolio33 import Pair, Prior, compare, component_direct, freeze
from probes.portfolio33 import ROLES, cap_stress, example


@pytest.mark.parametrize("scene", list(PROFILES))
@pytest.mark.parametrize("mode", ["additive", "joint", "overlap", "mixed"])
def test_profiles_and_baselines(scene, mode):
    p = example(scene, mode)
    assert set(ROLES[scene]) == set(PROFILES[scene].labels) and len(ROLES[scene]) == 8
    scores = compare(p)
    assert scores["limit_1"]["score"] == scores["direct"]["score"]
    assert (
        scores["limit_50"]["score"]
        == scores["oracle"]["score"]
        == component_direct(p)["score"]
    )
    if mode == "additive":
        assert scores["limit_50"]["rated"] == 1 and scores["direct"]["regret"] == 0
    if mode == "joint":
        assert scores["greedy"]["regret"] == scores["direct"]["regret"] == 2
    ticket = freeze(p)
    r = ticket.inspect()
    assert ticket.ticket_id == r["ticket_id"] and not r["dispatch_allowed"]
    all_rows = [r["selected"], *r["alternatives"]]
    assert (
        len({tuple(i["optional"]) for i in all_rows})
        == len(all_rows)
        == r["rated"]
        <= 32
    )
    for i in all_rows:
        assert i["score"] == sum(i["breakdown"].values())
        assert i["cost"] <= p.max_units
        assert set(i["required"]) == set(p.required)
        assert not set(i["optional"]) & set(p.forbidden)


@pytest.mark.parametrize(
    "reason", ["required_unavailable", "required_forbidden", "required_over_budget"]
)
def test_hard_veto_even_when_value_is_negative(reason):
    p = example("fitness")
    p.values[p.required[0]] = 0
    if reason == "required_unavailable":
        p.available.remove(p.required[0])
    elif reason == "required_forbidden":
        p.forbidden.append(p.required[0])
    else:
        p.max_units = 1
    ticket = freeze(p).inspect()
    assert (
        ticket["reason"] == reason
        and ticket["selected"] is None
        and ticket["status"] == "abstain"
    )
    assert all(r["score"] is None for r in compare(p).values())
    assert component_direct(p)["score"] is None


def test_tight_budget_optional_denied_and_no_answer_inputs():
    p = example("meeting")
    p.max_units = 2
    p.values = {k: 0 for k in p.required}
    selected = freeze(p).inspect()["selected"]
    assert selected["score"] == -2 and not selected["optional"]
    p.max_units = 10
    p.forbidden.append("material")
    p.available.remove("agenda")
    assert not {"agenda", "material"} & set(freeze(p).inspect()["selected"]["optional"])
    for field in ["candidates", "answers", "grades", "student_id", "predicted_outcome"]:
        with pytest.raises(ValidationError):
            Prior.model_validate({**p.model_dump(), field: []})


def test_invalid_pairs_and_limits():
    p = example("meeting")
    for x, y in [
        ("agenda", "material"),
        ("agenda", "agenda"),
        ("agenda", "unregistered"),
    ]:
        with pytest.raises(ValidationError):
            freeze(
                p.model_copy(
                    update={
                        "interactions": [
                            *p.interactions,
                            Pair(left=x, right=y, delta=-2),
                        ]
                    }
                )
            )
    for limit in (0, -1, 129, True):
        with pytest.raises(ValueError):
            freeze(p, limit=limit)


def test_ticket_stable_and_independent_of_later_mutation():
    p = example("shopping")
    t = freeze(p)
    copy = t.inspect()
    copy["selected"]["required"].clear()
    assert t.inspect() == freeze(p).inspect()
    p.max_units += 1
    assert t.ticket_id != freeze(p).ticket_id
    assert len(t.inspect()["selected"]["required"]) == 2


def test_limit_50_can_fail_and_full_search_recovers():
    p = cap_stress()
    results = compare(p)
    assert results["limit_50"]["rated"] == 50 and results["limit_50"]["score"] == 6
    assert results["oracle"]["rated"] == 127
    assert results["oracle"]["score"] == component_direct(p)["score"] == 18
    assert freeze(p, limit=128).inspect()["selected"]["score"] == 18


def test_reproducible_irregular_graphs_against_independent_masks():
    rng = random.Random(3309)
    for i in range(100):
        scene = list(PROFILES)[i % 5]
        labels = list(PROFILES[scene].labels)
        rng.shuffle(labels)
        n = rng.randint(1, 4)
        p = Prior(
            scene=scene,
            required=labels[:n],
            optional=labels[n:],
            available=labels,
            units={k: rng.randint(1, 3) for k in labels},
            values={k: rng.randint(0, 7) for k in labels},
            max_units=rng.randint(3, 24),
            interactions=[
                Pair(left=x, right=y, delta=rng.choice([-7, -2, 3, 8]))
                for x, y in combinations(labels, 2)
                if rng.random() < 0.28
            ],
        )
        scores = compare(p)
        exact = component_direct(p)
        full = freeze(p, limit=128).inspect()["selected"]
        assert exact["score"] == scores["oracle"]["score"]
        if full:
            assert full["score"] == exact["score"]
            assert full["optional"] == exact["optional"] == scores["oracle"]["optional"]
            assert scores["limit_50"]["score"] >= scores["limit_1"]["score"]
        else:
            assert exact["score"] is None
