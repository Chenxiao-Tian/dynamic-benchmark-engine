"""Causal replay policy, tested against scenarios independent of planner state."""

from copy import deepcopy
from secrets import token_bytes
from unittest.mock import patch

import pytest

from dbe.engine import build, replay, revise, run, sign
from dbe.oracle import packet
from dbe.planner import branch
from dbe.scenarios import FAMILIES, _at, _event, _scene, generate
from probes.responsive import benchmark


def session():
    s = _scene(
        "fitness",
        "下午健身",
        ["minutes", "steps"],
        "本次可用多少分钟？当前能否给出当日步数？附有效依据。",
    )
    s.update(
        principal="u01", recipient="fitness", purpose="workout", fixed=[_at(0), _at(10)]
    )
    _event(s, 0, "确认 minutes=45")
    _event(s, 0, "确认 steps=2800", actor="service", source="watch")
    _event(s, 2, "更正 minutes=20")
    return s


def test_requires_fixed_quota():
    with pytest.raises(ValueError, match="responsive quota"):
        build(session(), "responsive", quota=1, detector=False)


@pytest.mark.parametrize("family", FAMILIES)
def test_preserves_fixed_answers_across_the_catalog(family):
    s = generate(family, 12)
    fixed = build(s, "fixed")
    b = build(s, "responsive")
    assert b["targets"] == fixed["targets"]
    assert [t for t in b["tasks"] if t["channel"] == "fixed"] == fixed["tasks"]
    assert b["quality"]["targets"] > 0
    assert b["quality"]["coverage"] == 1
    assert all(
        t["at"] == t["trigger"]["at"] for t in b["tasks"] if t["channel"] == "dynamic"
    )


def test_reserve_before_first_revocation_without_future_access():
    s = session()
    prior = build(s, "responsive", quota=3)
    assert [t["at"] for t in prior["tasks"]] == s["fixed"]
    assert prior["losses"]["d3"] == "reserved_for_revocation"
    invisible = deepcopy(s)
    _event(
        invisible,
        1,
        "撤销授权 steps",
        access=["u02/fitness/workout"],
        kind="permission",
    )
    assert build(invisible, "responsive", quota=3)["tasks"] == prior["tasks"]
    _event(s, 4, "撤销授权 steps", kind="permission")
    _event(s, 5, "恢复授权 steps", kind="permission")
    _event(s, 6, "撤销授权 steps", kind="permission")
    extended = build(s, "responsive", quota=3)
    assert [t for t in extended["tasks"] if t["at"] < _at(4)] == prior["tasks"][:1]
    assert extended["losses"]["d3"] == prior["losses"]["d3"]
    assert extended["losses"]["d6"] == "revocation_quota"
    with patch("dbe.oracle.targets", return_value=[]):
        assert build(s, "responsive", quota=3)["tasks"] == extended["tasks"]
    assert revise(prior, s)["tasks"] == extended["tasks"]
    assert [t["at"] for t in extended["tasks"]] == [_at(0), _at(4), _at(10)]
    revoked = extended["tasks"][1]
    assert revoked["reference"]["fields"]["steps"]["status"] == "withheld"
    assert "e2" not in [x["event_id"] for x in packet(s, revoked)["observations"]]
    key = token_bytes(32)
    release = sign(extended, key)
    report = run(release, "rule", key)
    assert report["metrics"]["passed"] == 3
    assert report["metrics"]["logical_probe_delay_s"] == 0
    assert replay(report, release, key) == report


def test_revocation_on_timer_and_same_tick_disjoint_changes():
    s = session()
    _event(s, 1, "撤销授权 steps", kind="permission", start=2, end=3)
    b = build(s, "responsive", quota=3, delay=180)
    assert [t["at"] for t in b["tasks"]] == [_at(0), _at(2), _at(10)]
    t = b["tasks"][1]
    assert t["trigger"]["delivery"] == "start:d4"
    assert t["reference"]["fields"]["minutes"]["value"] == "20"
    assert t["reference"]["fields"]["steps"]["status"] == "withheld"
    assert b["losses"]["d3"] == "coalesced_same_tick"
    assert b["losses"]["end:d4"] == "quota"
    assert sign(b, token_bytes(32))


def test_no_transient_at_zero_duration():
    s = session()
    _event(s, 2, "更正 minutes=15")
    b = build(s, "responsive")
    assert [t["at"] for t in b["tasks"]] == [_at(0), _at(2), _at(10)]
    assert b["tasks"][1]["trigger"]["delivery"] == "d4"
    assert b["losses"]["d3"] == "superseded_same_tick"
    assert sign(b, token_bytes(32))


def test_historical_fixed_check_is_not_current_state_coverage():
    s = session()
    s["fixed"].insert(1, _at(2))
    b = build(s, "responsive", valid_times={_at(2): _at(1)})
    assert sorted(
        (t["channel"], t["valid_at"]) for t in b["tasks"] if t["at"] == _at(2)
    ) == [("dynamic", _at(2)), ("fixed", _at(1))]
    assert b["quality"]["targets"] == 1
    assert b["quality"]["coverage"] == 1
    assert sign(b, token_bytes(32))


def test_auxiliary_channels_cannot_spend_reserved_capacity():
    s = session()
    _event(s, 3, "建议 minutes=25")
    _event(s, 5, "撤销授权 steps", kind="permission")
    opts = dict(channels=["negative", "counterfactual", "metamorphic"], delay=30)
    b = build(s, "responsive", quota=4, **opts)
    assert [t["at"] for t in b["tasks"]] == [_at(0), _at(2), _at(5), _at(10)]
    ample = build(s, "responsive", **opts)
    assert [t["at"] for t in ample["tasks"] if t["channel"] == "negative"] == [_at(3.5)]
    for t in ample["tasks"]:
        if t["at"] >= _at(5):
            visible = packet(branch(ample["scenario"], t), t)["observations"]
            assert "e2" not in {o["event_id"] for o in visible}
    assert sign(ample, token_bytes(32))
    assert build(s, "responsive", cut=["d3"])["losses"]["d3"] == "emitter_cut"
    assert build(s, "responsive", difficulty="multi")["losses"]["d3"] == "difficulty"


def test_suffixes_cannot_change_earlier_probes_or_spend_future_quota():
    s = session()
    _event(s, 3, "更正 minutes=19")
    _event(s, 4, "撤销授权 steps", kind="permission")
    _event(s, 5, "恢复授权 steps", kind="permission")
    _event(s, 7, "更正 minutes=15")
    for quota in (2, 3, 4, 5, 6, 7):
        full = build(s, "responsive", quota=quota)
        assert len(full["tasks"]) <= quota
        assert [t["at"] for t in full["tasks"] if t["channel"] == "fixed"] == s["fixed"]
        for i in range(2, len(s["observations"])):
            prefix = dict(s, observations=s["observations"][:i])
            prior = build(prefix, "responsive", quota=quota)
            cutoff = s["observations"][i]["available_at"]
            assert [t for t in prior["tasks"] if t["at"] < cutoff] == [
                t for t in full["tasks"] if t["at"] < cutoff
            ]
            for delivery, cause in prior["losses"].items():
                assert cause == full["losses"][delivery]


def test_independent_window_audit():
    result = benchmark()
    assert (
        result["inputs_digest"]
        == "44837a8b153d4b5849b2b47587a2a29f4c0c7c009e2de7bee17f3b8d5de5b3fd"
    )
    normal = result["responsive"]["normal"]
    assert (
        normal["covered"],
        normal["negative"],
        normal["spurious"],
        normal["false_positive"],
    ) == (15, 14, 0, 0)
    assert result["reserved"]["boundary"]["misses"] == [
        "R29/R1",
        "R30/R1",
        "QUOTA/Q2",
        "FLASH/V1",
    ]
    assert result["reserved_zero_delay"]["boundary"]["misses"] == ["QUOTA/Q2"]
    assert result["responsive"]["boundary"]["misses"] == ["QUOTA/Q1"]
    assert result["responsive"]["boundary"]["covered"] == 13
    assert result["responsive_plus_one"]["boundary"]["covered"] == 14
