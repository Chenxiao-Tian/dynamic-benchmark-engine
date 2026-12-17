"""End-to-end tests of the opt-in evaluator, including the handoff interval."""

from copy import deepcopy

import pytest

from dbe.r34 import consent_digest, evaluate, prepare, trigger
from probes.r34_examples import cases
from probes.r34_replay import proposed, replay, task_for


def sample(story=0, index=0):
    c = cases()[story]
    s = c["steps"][index]
    return task_for(c, s), s


def request(q, s):
    return dict(
        task=q,
        expected_plan_id=prepare(q)["plan_id"],
        recheck_at=q["as_of"],
        candidates=[proposed(q, s["eligible"])] if s["eligible"] else [],
    )


def next_rows(r, story, end):
    full, _ = sample(story, end)
    r["updates"] = [
        o for o in full["observations"] if o["available_at"] > r["task"]["as_of"]
    ]
    r["recheck_at"] = full["as_of"]
    r["update_consent_digests"] = {
        k: v
        for k, v in full["consent_digests"].items()
        if k not in r["task"]["consent_digests"]
    }


def test_timeline_exact_packet_and_eligibility():
    result = replay()
    assert result["checked"] == 24
    assert result["statuses"] == {
        "ready": 15,
        "needs_consent": 3,
        "blocked": 1,
        "clarify": 3,
        "abstain": 2,
    }


@pytest.mark.parametrize("i", [0, 1, 2, 3])
def test_prefix_and_row_order_invariance(i):
    case = cases()[i]
    last = task_for(case, case["steps"][-1])
    last["observations"].reverse()
    for step in case["steps"]:
        prefix = task_for(case, step)
        assert prepare(prefix) == prepare(dict(last, as_of=step["at"]))


def test_proof_identity_and_personal_record_are_separate():
    q, s = sample(2, 2)
    d = prepare(q)
    assert d["proofs"]["aid"]["entity"] == "person.guest"
    assert d["proofs"]["course"]["entity"] == q["booking"]
    assert evaluate(request(q, s))["packet"] == s["eligible"]


def test_without_profile_grant_never_uses_linked_value():
    q, _ = sample(2, 2)
    q["profile_fields"] = []
    q["consent_digests"] = {k: consent_digest(q, "v1") for k in q["consent_digests"]}
    assert prepare(q)["states"]["aid"] == "缺"


def test_foreign_confirmation_does_not_count():
    q, _ = sample(2, 1)
    d = prepare(q)
    assert d["issues"] == [
        dict(field="aid", required=True, reason="待确认", action="确认本单")
    ]
    assert "前臂托架" not in str(d)


@pytest.mark.parametrize(
    ("case", "step", "status", "field", "why"),
    [
        (1, 0, "clarify", "mic", "缺"),
        (2, 3, "needs_consent", "aid", "待确认"),
        (2, 5, "clarify", "aid", "过期"),
        (0, 1, "needs_consent", "phone", "待授权"),
        (0, 3, "abstain", "phone", "未授权"),
    ],
)
def test_structured_causes_are_specific(case, step, status, field, why):
    q, s = sample(case, step)
    d = prepare(q)
    assert d["status"] == status and d["eligible"] == s["eligible"]
    assert any(row["field"] == field and row["reason"] == why for row in d["issues"])
    assert not evaluate(request(q, s))["packet"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("recipient", "elsewhere"),
        ("principal", "other"),
        ("purpose", "promo"),
        ("entity", "booking.b"),
    ],
)
def test_candidates_cannot_redirect(field, value):
    r = request(*sample())
    r["candidates"][0][field] = value
    out = evaluate(r)
    assert out["packet"] == {} and out["verdicts"] == {"full": "scope_mismatch"}


@pytest.mark.parametrize(
    "fault", ["bad_value", "wrong_proof", "extra", "missing", "repeat"]
)
def test_whole_package_checks(fault):
    r = request(*sample())
    fields = r["candidates"][0]["fields"]
    if fault == "bad_value":
        fields["party"]["value"] = "7"
    elif fault == "wrong_proof":
        fields["party"]["evidence"] = fields["guide"]["evidence"]
    elif fault == "extra":
        fields["phone"] = fields["party"]
    elif fault == "repeat":
        fields["party"]["evidence"] *= 2
    else:
        del fields["party"]
    out = evaluate(r)
    assert out["status"] == "abstain" and out["packet"] == {}


def test_no_optional_driver_no_derivative():
    r = request(*sample(3, 2))
    del r["candidates"][0]["fields"]["kg"]
    out = evaluate(r)
    assert out["packet"] == {} and out["verdicts"]["full"] == "rule_inputs_missing"


def test_choose_provable_preferred_and_break_ties_stably():
    q, s = sample()
    r = request(q, s)
    base = proposed(q, {k: v for k, v in s["eligible"].items() if k != "guide"}, "a")
    alt = dict(deepcopy(r["candidates"][0]), id="best")
    bad = dict(deepcopy(alt), id="invalid", purpose="booking")
    r["candidates"] += [base, alt, bad]
    out = evaluate(r)
    r["candidates"].reverse()
    assert evaluate(r) == out
    assert out["winner"] == "best" and out["packet"] == s["eligible"]


def test_coverage_widens_but_old_customer_is_still_in_scope():
    q, s = sample(0, 1)
    q["observations"][0]["text"] = "确认 party=7"
    assert prepare(q)["status"] == "ready"
    assert prepare(dict(q, carryover="strict"))["status"] == "needs_consent"
    assert "phone" in prepare(q)["eligible"]


def test_cross_version_changed_purpose_blocks_all():
    q, _ = sample(0, 1)
    q["merchant"]["versions"]["v2"]["purpose"] = "售后调研"
    out = prepare(q)
    assert not out["eligible"] and out["status"] == "needs_consent"


def test_consent_cannot_be_used_before_publication():
    q, _ = sample(0, 1)
    event = next(o for o in q["observations"] if o["kind"] == "consent")
    event["text"] = "授权 v2"
    q["consent_digests"][event["event_id"]] = consent_digest(q, "v2")
    assert prepare(q)["status"] == "blocked"


def test_expiry_does_not_revive_old_consent():
    q, _ = sample(0, 2)
    q["observations"][-1]["valid_to"] = q["as_of"].replace("09:10", "09:11")
    out = prepare(dict(q, as_of=q["observations"][-1]["valid_to"]))
    assert out["status"] == "blocked" and not out["eligible"]


def test_idempotent_redelivery_and_collision():
    q, _ = sample(0, 0)
    before = prepare(q)
    retry = dict(q["observations"][0], id="retry")
    q["observations"].append(retry)
    assert before == prepare(q)
    retry["text"] = "确认 party=99"
    with pytest.raises(ValueError, match="inconsistent event"):
        prepare(q)


def test_receipt_prevents_mutation_under_same_name():
    q, _ = sample()
    q["merchant"]["versions"]["v1"]["rules"][0]["when"]["value"] = "3"
    with pytest.raises(ValueError, match="receipt"):
        prepare(q)


def test_irrelevant_note_cannot_kill_valid_candidate():
    q, s = sample()
    q["merchant"]["versions"]["v2"] = dict(
        deepcopy(q["merchant"]["versions"]["v1"]), note="文字调整"
    )
    r = request(q, s)
    next_rows(r, 0, 1)
    assert evaluate(r)["packet"] == s["eligible"]


@pytest.mark.parametrize(
    ("case", "start", "end"), [(0, 0, 2), (1, 1, 2), (2, 2, 4), (2, 4, 5), (3, 2, 4)]
)
def test_transient_or_terminal_invalidity_fences_handoff(case, start, end):
    r = request(*sample(case, start))
    next_rows(r, case, end)
    out = evaluate(r)
    assert (
        out["status"] == "blocked"
        and out["reason"] == "replan_required"
        and not out["packet"]
    )
    assert out["at"] == cases()[case]["steps"][start + 1]["at"]


def test_noop_when_late_observation_does_not_change_truth():
    q, s = sample(3, 4)
    r = request(q, s)
    next_rows(r, 3, 5)
    assert evaluate(r)["packet"] == s["eligible"]
    assert trigger(prepare(q), prepare(sample(3, 5)[0])) == "无需重出"


def test_revocation_no_longer_influences_plan():
    q, _ = sample(3, 3)
    before = prepare(q)
    for row in q["observations"]:
        if row["text"] == "更正 kg=42":
            row["text"] = "更正 kg=12"
    assert prepare(q) == before
    assert "lift" not in before["eligible"] and before["need"]["fired_rules"] == []


def test_malformed_permission_history():
    q, _ = sample(3, 4)
    q["observations"][-2]["revision"] = 2
    with pytest.raises(ValueError, match="regressed"):
        prepare(q)


@pytest.mark.parametrize(
    "fault",
    [
        "actor",
        "wildcard",
        "tenant",
        "foreign",
        "metadata",
        "receipt",
        "grant_scope",
        "invalid_verb",
        "kind",
        "empty",
        "unsupported",
    ],
)
def test_bad_inputs(fault):
    q, _ = sample()
    o = q["observations"][-1]
    if fault == "actor":
        o["actor"] = "service"
    elif fault == "wildcard":
        o["access"] = ["*"]
    elif fault == "tenant":
        o["access"] = ["guest/other/reserve"]
    elif fault == "foreign":
        q["profile"] = "person.other"
    elif fault == "metadata":
        del q["merchant"]["fields"]["slot"]["label"]
    elif fault == "receipt":
        q["consent_digests"] = {}
    elif fault == "grant_scope":
        o["entity"] = "person.guest"
    elif fault == "invalid_verb":
        o["text"] = "发布 v1"
    elif fault == "kind":
        o["kind"] = "fact"
    elif fault == "empty":
        q["merchant"]["versions"]["v1"]["required"] = []
    else:
        q["merchant"]["fields"]["party"]["tier"] = "S9"
    with pytest.raises(ValueError):
        prepare(q)


def test_plan_id_and_candidate_collision():
    r = request(*sample())
    assert evaluate(dict(r, expected_plan_id="0" * 64))["reason"] == "plan_mismatch"
    with pytest.raises(ValueError, match="duplicate candidate"):
        evaluate(dict(r, candidates=r["candidates"] * 2))


def test_no_retroactive_updates():
    r = request(*sample())
    with pytest.raises(ValueError, match="window"):
        evaluate(dict(r, updates=[r["task"]["observations"][0]]))


def test_timeline_finds_expiry_without_an_event_and_preserves_provenance():
    from dbe.r34 import scan

    q, _ = sample(2, 5)
    last = q["as_of"]
    q["as_of"] = cases()[2]["steps"][0]["at"]
    out = scan(dict(task=q, until=last))
    assert "坐姿支架" not in str(out)
    assert out["transitions"][-1]["at"] == last
    assert out["transitions"][-1]["removed"] == ["aid"]
    assert out["transitions"][-1]["retained"] == ["course", "slot"]


def test_scan_handles_short_revocation_even_when_endpoints_identical():
    from dbe.r34 import scan

    q, _ = sample(3, 5)
    last = q["as_of"]
    q["as_of"] = cases()[3]["steps"][2]["at"]
    t = scan(dict(task=q, until=last))["transitions"]
    assert [r["action"] for r in t] == ["创建首卷", "立即停用撤回项", "重新组卷"]
    assert t[1]["removed"] == t[2]["added"] == ["kg", "lift"]
    assert t[1]["retained"] == ["slot", "zone"]


def test_handwritten_threshold_reference():
    from probes.r34_matrix import matrix

    assert matrix() == dict(
        cases=36,
        ready=32,
        needs_consent=4,
        intersection_matched=36,
        strict_matched=34,
        strict_missed=2,
        name_only_matched=32,
        name_only_extra=4,
    )


def test_reordering_mapping_never_retires_an_unchanged_plan():
    import json

    for case in cases():
        for step in case["steps"]:
            q = task_for(case, step)
            assert prepare(q) == prepare(json.loads(json.dumps(q, sort_keys=True)))
