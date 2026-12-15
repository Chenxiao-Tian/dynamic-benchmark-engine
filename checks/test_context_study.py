"""Guard claims about synthetic selection and avoid testing labels on production paths."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from dbe.wire import digest
from probes import context_study as study
from probes.context_controls import N_POOLS, PAPERS, context_pools


def test_reproducible_development_replay(tmp_path: Path) -> None:
    a = tmp_path / "first"
    b = tmp_path / "second"
    report = study.run(a)
    assert report == study.run(b, expect_policy=report["policy_sha256"])
    assert json.loads((a / "summary.json").read_text()) == report
    for name, expected in report["files_sha256"].items():
        assert sha256((a / name).read_bytes()).hexdigest() == expected
    with pytest.raises(FileExistsError):
        study.run(a)
    split = report["splits"]["development"]
    assert split["legacy_choices_sha256"] == study.LEGACY_WITNESS
    assert split["intents"] == 20
    assert split["trials"] == 20 * N_POOLS
    assert split["upper_bound"] == 557
    assert split["old_history_changed"] == 16
    assert split["paper"]["old_paper"]["exact"] == 13
    assert split["paper"]["old_history_paper"]["exact"] == 3
    assert len(set(PAPERS)) == 50
    methods = split["methods"]
    for k, n in {
        "fixed": 66,
        "old_direct": 455,
        "old_selected": 406,
        "old_rerank": 428,
        "old_top3": 419,
    }.items():
        assert methods[k]["success"] == n
    for k, m in methods.items():
        assert m["success"] + m["incorrect"] + m["abstain"] == 640
        assert (
            m["with_preference"]
            <= split["preference_upper_bound"]
            <= split["upper_bound"]
        )
        assert m["success"] <= split["upper_bound"]
        if k != "selected":
            paired = split["paired_vs"][k]
            assert (
                paired["wins"] - paired["losses"]
                == methods["selected"]["success"] - m["success"]
            )
    assert sum(split["failure"].values()) + methods["selected"]["success"] == 640
    matched = split["matched_direct"]
    assert matched["deliveries"] == methods["selected"]["deliveries"]
    assert (
        matched["expected_success"] + matched["expected_incorrect"]
        == matched["deliveries"]
    )
    assert methods["selected"]["success"] > methods["old_selected"]["success"]
    assert methods["selected"]["incorrect"] < methods["old_selected"]["incorrect"]


def test_shared_inputs_and_labels_are_separate() -> None:
    pools = context_pools()
    assert digest(pools) == study.POOL_SHA
    assert len(pools) == N_POOLS and all(len(set(pool)) == 24 for pool in pools)
    label = study.load_labels("development")[1]  # H02
    picks = study.decide(label["brief"], label["goal"], pools)
    assert digest(pools) == study.POOL_SHA
    first = study.evaluate(label, picks, pools)
    alternate = study.evaluate(
        dict(label, must=["mode", "format", "focus"]), picks, pools
    )
    assert first["decision"] == alternate["decision"]
    assert all(
        x["picks"] == y["picks"]
        for x, y in zip(first["trials"], alternate["trials"], strict=True)
    )
    assert not first["missing"] and alternate["missing"]
    assert sum("selected" in t["success"] for t in first["trials"]) == 27
    assert sum("old_selected" in t["success"] for t in first["trials"]) == 1


def test_matched_delivery_count_does_not_select_using_labels() -> None:
    rows: list[study.Row] = [
        dict(direct_score=30, picks=dict(selected=0, direct=0), success=["direct"]),
        dict(direct_score=30, picks=dict(selected=None, direct=0), success=[]),
        dict(direct_score=20, picks=dict(selected=None, direct=0), success=["direct"]),
    ]
    score = study._matched_direct(rows)
    assert score["expected_success"] == score["expected_incorrect"] == 0.5
    assert score["boundary"] == dict(score=30, accepted=1, tied=2)
    assert study._matched_direct(list(reversed(rows))) == score
    rows[0]["picks"]["selected"] = None
    assert study._matched_direct(rows)["error_if_delivered"] is None


def test_policy_pin_checked_before_opening_a_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(*args: object) -> None:
        pytest.fail("read labels before checking the policy fingerprint")

    monkeypatch.setattr(study, "load_labels", deny)
    with pytest.raises(ValueError, match="fingerprint"):
        study.run(tmp_path / "probe", "blind", "wrong-pin")
    assert not (tmp_path / "probe").exists()
