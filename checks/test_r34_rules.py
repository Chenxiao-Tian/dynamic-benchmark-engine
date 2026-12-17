"""Tests for conditional requests, independent of the merchant replay path."""

import copy
import itertools

import pytest

from dbe.r34_rules import compare, resolve, scope, validate


def atom(field, value, op=">="):
    return {"field": field, "op": op, "value": str(value)}


def catalog(before=None, after=None):
    def version(test):
        return {
            "purpose": "coordinate a seminar",
            "required": ["size"],
            "optional": ["start", "track"],
            "forbidden": [],
            "rules": []
            if test is None
            else [{"id": "staff", "when": test, "require": ["assistant"]}],
        }

    return {
        "id": "seminar",
        "initial_version": "a",
        "fields": {
            key: {"label": key, "tier": "S3" if key == "medical" else "S2"}
            for key in ("size", "start", "track", "assistant", "medical", "note")
        },
        "versions": {"a": version(before), "b": version(after)},
    }


def test_thresholds_and_base():
    m = catalog(atom("size", 7), atom("size", 5))
    assert compare(m, "a", "b")["assistant"] == "expanded"
    assert compare(m, "b", "a")["assistant"] == "narrowed"
    assert compare(m, "a", "a")["assistant"] == "unchanged"
    assert scope(m, "b") == {"size", "start", "track", "assistant"}
    assert not resolve(m, "b", {})["fired_rules"]
    assert resolve(m, "b", {"size": "10"})["required"] == ["size", "assistant"]
    n = m["versions"]["b"]
    n["optional"].remove("start")
    n["required"].append("start")
    assert compare(m, "a", "b")["start"] == "unchanged"
    n["purpose"] = "travel planning"
    assert set(compare(m, "a", "b").values()) == {"changed"}


def test_composed_conditions_and_side_effects():
    after = {
        "all": [
            atom("size", 5),
            {"any": [atom("start", "13:00"), atom("track", "lab", "==")]},
        ]
    }
    m = catalog(atom("size", 7), after)
    assert compare(m, "a", "b")["assistant"] == "changed"
    assert not resolve(m, "b", {"size": "8", "start": "12:59"})["fired_rules"]
    assert resolve(m, "b", {"size": "5", "start": "13:00"})["fired_rules"] == ["staff"]
    assert resolve(m, "b", {"size": "6", "track": "lab"})["fired_rules"] == ["staff"]
    assert not resolve(m, "b", {"start": "16:00", "track": "lab"})["fired_rules"]
    m["versions"]["a"]["rules"][0]["when"] = atom("size", 5)
    assert compare(m, "a", "b")["assistant"] == "narrowed"


def test_deny_overrides_and_promotion_does_not_leak():
    m = catalog(atom("size", 3), atom("size", 3))
    m["versions"]["b"]["rules"].extend(
        [
            {
                "id": "external",
                "when": atom("track", "remote", "=="),
                "forbid": ["assistant"],
            },
            {"id": "night", "when": atom("start", "20:00"), "require": ["start"]},
        ]
    )
    out = resolve(m, "b", {"track": "remote", "size": "5", "start": "20:05"})
    assert out == {
        "required": ["size", "start"],
        "optional": ["track"],
        "forbidden": ["assistant"],
        "fired_rules": ["staff", "external", "night"],
    }
    assert compare(m, "a", "b")["assistant"] == "narrowed"
    assert compare(m, "a", "b")["start"] == "unchanged"


@pytest.mark.parametrize(
    "condition",
    [
        atom("assistant", 2),
        atom("medical", 1),
        atom("unknown", 1),
        {"all": []},
        {"not": atom("size", 1)},
        {"any": [atom("size", 1)], "all": [atom("size", 0)]},
        atom("start", "24:02"),
        atom("size", "NaN"),
        atom("size", "1", "approx"),
        {"field": "size", "op": ">", "value": True},
    ],
)
def test_bad_condition_rejected(condition):
    m = catalog(condition)
    m["versions"]["a"]["optional"].append("medical")
    with pytest.raises(ValueError):
        validate(m)


def test_conditional_removal_cannot_influence_another_rule():
    m = catalog(atom("size", 2))
    m["versions"]["a"]["rules"].append(
        {"id": "remove", "when": atom("start", "15:00"), "forbid": ["size"]}
    )
    with pytest.raises(ValueError):
        validate(m)


@pytest.mark.parametrize("value", ["eight", " 6", None, 6, "06:00", "Inf"])
def test_mistyped_live_values(value):
    with pytest.raises(ValueError):
        resolve(catalog(atom("size", 2)), "a", {"size": value})


def test_delta_boundaries_and_missing_distinguished():
    m = catalog(atom("start", "11:59", ">"), atom("start", "12:00"))
    assert compare(m, "a", "b")["assistant"] == "unchanged"
    m = catalog(atom("size", "1.1", ">"), atom("size", "1.100000000001"))
    assert compare(m, "a", "b")["assistant"] == "narrowed"
    m = catalog({"any": [atom("track", "lab", "=="), atom("track", "lab", "!=")]}, None)
    m["versions"]["b"]["optional"].append("assistant")
    assert compare(m, "a", "b")["assistant"] == "expanded"


def test_unprovable_delta_is_local_to_the_field():
    terms = [atom(f, x) for f in ("start", "size", "track") for x in range(20)]
    m = catalog({"all": terms}, {"any": terms})
    before = copy.deepcopy(m)
    delta = compare(m, "a", "b")
    assert delta["assistant"] == "unknown"
    assert delta["start"] == "unchanged" and before == m


def test_clock_relations_agree_with_direct_exhaustive_calculation():
    def pred(cut, op):
        return atom("start", f"{cut // 60:02}:{cut % 60:02}", op)

    for a, b in itertools.product((0, 1, 599, 1438, 1439), repeat=2):
        left = {i for i in range(1440) if i > a}
        right = {i for i in range(1440) if i >= b}
        want = (
            "narrowed" if right < left else "expanded" if left < right else "unchanged"
        )
        assert (
            compare(catalog(pred(a, ">"), pred(b, ">=")), "a", "b")["assistant"] == want
        )


def test_mixed_version_types_and_disjoint_rule_sets():
    m = catalog(atom("start", 10), atom("start", "10:00"))
    assert compare(m, "a", "b")["assistant"] == "unknown"
    m["versions"]["a"]["rules"].append(
        {"id": "new", "when": atom("start", "09:00"), "optional": ["note"]}
    )
    with pytest.raises(ValueError):
        validate(m)


def test_all_compound_relations_against_independent_truth_sets():
    """Compute all pairwise inclusions without using resolve or its parser."""
    conditions = [
        (atom("size", 11), lambda n, h: n is not None and n >= 11),
        (atom("size", 8, ">"), lambda n, h: n is not None and n > 8),
        (atom("size", 11, "!="), lambda n, h: n is not None and n != 11),
        (atom("start", "10:00"), lambda n, h: h is not None and h >= 600),
        (atom("start", "10:01", "<"), lambda n, h: h is not None and h < 601),
    ]
    witnesses = list(
        itertools.product([None, 7, 8, 9, 11, 12], [None, 599, 600, 601, 602])
    )
    cases = []
    for (first, left), (second, right), mode in itertools.product(
        conditions, conditions, ["all", "any"]
    ):
        combined = all if mode == "all" else any
        cases.append(
            (
                {mode: [first, second]},
                {x for x in witnesses if combined([left(*x), right(*x)])},
            )
        )
    for (old, before), (new, after) in itertools.product(cases, repeat=2):
        if before == after:
            expected = "unchanged"
        elif before < after:
            expected = "expanded"
        elif after < before:
            expected = "narrowed"
        else:
            expected = "changed"
        assert compare(catalog(old, new), "a", "b")["assistant"] == expected
