"""Exercise the confirmation harness only on already-known regressions."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest

from probes import context_confirm as confirm
from probes import context_study as study
from probes.context_controls import LEGACY_ARMS, context_pools


def test_pins_are_validated_before_opening_data(tmp_path: Path) -> None:
    assert len(confirm.CONFIRM_SHA) == 64
    assert study.digest(study.source_hashes()) == confirm.V1_PIN
    with pytest.raises(ValueError, match="fingerprint"):
        confirm.run(tmp_path / "out", "development", "incorrect")
    assert not (tmp_path / "out").exists()


def test_replay_decisions_and_bound(tmp_path: Path) -> None:
    out = tmp_path / "known"
    report = confirm.run(out)
    assert set(report["splits"]) == {"development", "blind"}
    for name, sha in report["files_sha256"].items():
        assert sha == sha256((out / name).read_bytes()).hexdigest()
    for split, stats in report["splits"].items():
        assert report["files_sha256"][f"{split}.v1.json"] == confirm.V1_RECORDS[split]
        a, b = stats["v1"], stats["v2"]
        assert a["trials"] == b["trials"] == 32 * a["intents"]
        for arm in LEGACY_ARMS:
            assert a["methods"][arm] == b["methods"][arm]
        upper = stats["posthoc_perfect_structured_goal"]
        assert upper["success"] == b["upper_bound"]
        assert upper["with_preference"] == b["preference_upper_bound"]
        assert upper["incorrect"] == 0
        assert sum(b["status_counts"].values()) == b["intents"]
        assert b["proposal_checks"]["any_cover"] >= b["paper"]["paper"]["contains_all"]
        paired = stats["v2_selected_minus_v1_selected"]
        delta = (
            b["methods"]["selected"]["success"] - a["methods"]["selected"]["success"]
        )
        assert paired["wins"] - paired["losses"] == delta
        assert paired["delta"] == delta / b["trials"]
        for arm in (
            "v1_selected",
            "old_selected",
            "direct",
            "direct_threshold",
            "single",
        ):
            c = a["methods"]["selected"] if arm == "v1_selected" else b["methods"][arm]
            u = (
                b["methods"]["selected"]["utility_per_trial"][1]["value"]
                - c["utility_per_trial"][1]["value"]
            )
            assert b["utility_selected_minus"][arm]["delta"] == pytest.approx(u)
    with pytest.raises(FileExistsError):
        confirm.run(out)


def test_scoring_label_cannot_change_first_stage() -> None:
    pools = context_pools()
    label = study.load_labels("development")[1]
    _, draft, plan = confirm.decide(label["brief"], label["goal"], pools)
    correct = study.evaluate(label, draft, pools)
    alternate = study.evaluate(
        dict(label, must=["minutes", "mode", "format"]), draft, pools
    )
    assert correct["decision"] == alternate["decision"]
    assert correct["missing"] != alternate["missing"]
    assert len(plan["papers"]) == 50
    assert all(
        a["picks"] == b["picks"]
        for a, b in zip(correct["trials"], alternate["trials"], strict=True)
    )
