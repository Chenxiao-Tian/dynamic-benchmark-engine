"""Regression tests for the offline evaluator. Public synthetic examples only."""

from probes.context_eval_next.audit import compare, inspect_papers, threshold


def test_no_output_is_not_a_success_or_a_joint_output():
    a = {"x": ["1", ["ok"]]}
    b = {"x": ["2", ["other"]]}
    arms = [(a, a), (a, b), (a, {}), ({}, b), ({}, {})]
    assert compare(arms) == dict(
        both=2,
        trial_only=1,
        control_only=1,
        neither=1,
        fields_differ=0,
        values_differ=1,
        evidence_differ=1,
    )


def test_matched_threshold_and_eligibility():
    # Scores 20/20/30 cannot match 2 outputs. Tie rule prefers fewer outputs.
    assert threshold([20, 20, 30], 2) == 30
    assert threshold([20, None, 30], 2) == 20
    r = inspect_papers([["a"], ["a", "b"]], [["a"]], ["a"], {"a", "b"})
    assert r["generated_exact"] and not r["eligible_exact"]
    assert r["eligible_count"] == 1 and not r["selected_exact"]


def test_seals_block_replacement_and_wrong_digest(tmp_path):
    import pytest

    from probes.context_eval_next.__main__ import _forecast, _read, _write

    path = tmp_path / "sealed.json"
    pin = _write(path, dict(version="V"))
    with pytest.raises(FileExistsError):
        _write(path, dict(version="v2"))
    assert _read(path, pin) == {"version": "V"}
    path.write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        _read(path, pin)
    with pytest.raises(ValueError, match="unbalanced"):
        _forecast([], 30)


def test_wrong_proof_in_trimmed_field_invalidates_winner():
    from probes.context_eval_next.score import judge

    scope = dict(principal="test", recipient="x", entity="t", purpose="p")
    label = dict(
        required=["a"],
        optional=[],
        forbidden=[],
        facts={"a": ["1", ["ok"]], "b": ["2", ["fact"]]},
        trigger=True,
    )
    winner = dict(
        scope,
        id="p",
        fields={
            "a": dict(value="1", evidence=["ok"]),
            "b": dict(value="2", evidence=["wrong"]),
        },
    )
    arm = dict(status="ready", winner="p", output={"a": ["1", ["ok"]]})
    result = judge(arm, [winner], scope, label)
    assert result["invalid_package"] and result["violation"] and not result["complete"]
    winner["fields"]["b"]["evidence"] = ["fact"]
    assert judge(arm, [winner], scope, label)["complete"]
    label.update(forbidden=["b"])
    arm["output"]["b"] = ["2", ["fact"]]
    assert judge(arm, [winner], scope, label)["forbidden"]


def test_public_pools_and_frozen_plan():
    from dbe.context_demo import fixture
    from dbe.context_types import Demo
    from probes.context_eval_next.predict import predict

    src = fixture(Demo(scene="fitness", variant="base"))
    record = predict(src.task, [src.candidates, []], 30)
    first, second = [pool["arms"] for pool in record["pools"]]
    assert first["multi"]["status"] == "ready"
    assert all(not r["shadow"]["preview_differs"] for r in record["pools"])
    assert first["multi"]["output"] == first["locked_hard"]["output"]
    assert first["multi"]["winner"] not in ("C07", "C08")
    assert second["multi"]["status"] == "abstain"
    assert len(record["matrix"]["single"]["generated"]) == 1
    assert (
        record["matrix"]["new_generator_old_rank"]["generated"]
        == record["matrix"]["new_generator_new_rank"]["generated"]
    )


def test_repeated_pools_are_not_independent_users():
    from probes.context_eval_next.audit import outcome, paired

    yes = outcome({"a": ["1", ["ok"]]}, True, "ready")
    no = outcome({}, False, "abstain")
    rows = [
        dict(scene="a", group=i, trial=u, old=v)
        for i, (u, v) in enumerate([(yes, no), (no, yes)])
    ]
    interval = paired(rows * 32, "trial", "old")["complete"]
    assert interval == dict(delta=0, p025=-1, p975=1)


def test_local_preview_statuses_are_not_receipts():
    from dbe.context_demo import fixture
    from dbe.context_types import Demo
    from probes.context_eval_next.predict import predict

    for variant, status in (
        ("noise", "unchanged"),
        ("revoke", "abstain"),
        ("expired", "abstain"),
    ):
        src = fixture(Demo(scene="fitness", variant=variant))
        trial = predict(src.task, [src.candidates], 30)["pools"][0]
        assert trial["shadow"]["status"] == status
        assert not trial["shadow"]["status_differs"]
        assert not trial["arms"]["multi"]["output"]
