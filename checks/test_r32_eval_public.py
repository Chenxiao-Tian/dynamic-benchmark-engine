"""Synthetic public fixtures only. No service or recognizer contributes labels."""

from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from probes.r32_eval.corpus import locked_material
from probes.r32_eval.grade import grade, thresholds


def small():
    field = dict(status="known", value="A", evidence=["r1"])
    task = dict(entity="e", principal="a", purpose="p", recipient="r")
    pool = [dict(**task, id="A", fields={"first": field, "hidden": field})]
    label = dict(
        required=["first"],
        optional=[],
        forbidden=[],
        action="start",
        facts={"first": ["A", ["r1"]], "hidden": ["A", ["r1"]]},
    )
    result = dict(winner="A", status="ready", output={"first": ["A", ["r1"]]})
    return result, pool, task, label


def test_packet_integrity_before_projection():
    result, pool, task, label = small()
    assert grade(result, pool, task, label)["complete"]
    label["forbidden"] = ["hidden"]
    bad = grade(result, pool, task, label)
    assert bad["violation"] and not bad["forbidden"] and bad["invalid_package"]
    label["forbidden"] = []
    del pool[0]["fields"]["first"]
    missing = grade(result, pool, task, label)
    assert (
        missing["projection_failure"]
        and missing["violation"]
        and not missing["complete"]
    )


def test_stop_rejects_even_correct_claim_and_is_not_success():
    result, pool, task, label = small()
    label["action"] = "stop"
    bad = grade(result, pool, task, label)
    assert bad["unwanted"] and bad["violation"] and bad["incorrect"]
    held = grade(dict(winner=None, status="abstain", output={}), pool, task, label)
    assert held["nonservice_state_correct"] and not held["complete"]
    assert not held["incorrect"] and not held["violation"]


def test_role_integrity_and_wrong_recipient():
    result, pool, task, label = small()
    with pytest.raises(ValueError):
        grade(result, pool + pool, task, label)
    pool[0]["principal"] = "other"
    assert grade(result, pool, task, label)["invalid_package"]
    pool[0]["principal"] = "a"
    label["facts"]["first"][1] = ["r2"]
    assert grade(result, pool, task, label)["stale"]


def test_immutable_balanced_design():
    inputs, labels = locked_material()
    assert len(inputs) == len(labels) == 120
    assert set(Counter(x["group"] for x in labels).values()) == {2}
    assert set(Counter(x["scene"] for x in labels).values()) == {24}
    assert all(set(x) == {"task", "pools"} and len(x["pools"]) == 3 for x in inputs)
    assert all(
        len({i["id"] for i in pool}) == len(pool) == 24
        for x in inputs
        for pool in x["pools"]
    )
    assert Counter(x["action"] for x in labels) == dict(
        start=60, replan=25, skip=15, stop=10, refresh=5, clarify=5
    )
    for x, y in zip(inputs, labels, strict=True):
        assert not (
            set(x["task"]) & {"requirements", "proposals", "expected", "label", "group"}
        )
        if y["variant"] == "correction":
            assert any(v[1] == ["r9"] for v in y["facts"].values())
        if y["variant"] == "future":
            assert x["task"]["at"] < x["task"]["observations"][-1]["available_at"]
            assert not any(v[1] == ["r9"] for v in y["facts"].values())


def test_utility_and_noninferiority_limits():
    good = dict(
        utility={"p025": 0.02001}, complete={"p025": -0.01}, incorrect={"p975": 0.01}
    )
    assert thresholds(good)["pass"]
    for key, lim in [("utility", 0.02), ("complete", -0.011), ("incorrect", 0.011)]:
        case = deepcopy(good)
        case[key][next(iter(case[key]))] = lim
        assert not thresholds(case)["pass"]
    assert not thresholds(dict(good, utility=None))["pass"]


def test_manifest_and_replacement_protection(tmp_path):
    from probes.r32_eval.__main__ import manifest, save

    probe = manifest(Path(__file__).resolve().parents[1])
    assert all(
        name in probe
        for name in ["dbe/exam.py", "dbe/context_fence.py", "dbe/context_flow.py"]
    )
    file = tmp_path / "witness.json"
    save(file, {"test": 1})
    with pytest.raises(FileExistsError):
        save(file, {"test": 2})


def test_archive_refuses_inconsistent_reference(tmp_path):
    from probes.r32_eval.__main__ import save
    from probes.r32_eval.verify_archive.__main__ import verify

    path = tmp_path / "summary.json"
    digest = save(path, dict(prediction_lock="initial"))
    with pytest.raises(ValueError, match="different runs"):
        verify(tmp_path, "other", digest)
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="artifact changed"):
        verify(tmp_path, "initial", digest)


def test_source_drift_fails_before_scoring(tmp_path):
    from probes.r32_eval.__main__ import read, save, stable

    initial = [{"time_ms": 1, "fields": ["field"]}]
    later = [{"time_ms": 2, "fields": ["field"]}]
    changed = [{"time_ms": 1, "fields": ["other"]}]
    assert stable(initial) == stable(later)
    assert stable(initial) != stable(changed)
    path = tmp_path / "predictions.json.gz"
    pin = save(path, initial)
    assert read(path, pin) == initial
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError, match="artifact changed"):
        read(path, pin)
