"""Evidence and permission properties, independently constructed raw inputs."""

import ast
from copy import deepcopy
from itertools import permutations
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dbe.grading import grade, validate, witness
from dbe.oracle import packet, reference, targets, visible


def t(m):
    return f"2026-12-08T09:{m:02d}:00+08:00"


def event(i, text, **options):
    return dict(
        {
            "id": f"d{i}",
            "event_id": f"e{i}",
            "entity": "meeting",
            "source": "chat",
            "actor": "organizer",
            "revision": i,
            "kind": "message",
            "text": text,
            "occurred_at": t(i),
            "observed_at": t(i),
            "available_at": t(i),
            "valid_from": t(i),
            "valid_to": None,
            "access": ["*"],
        },
        **options,
    )


def scene(*obs, fields=None):
    return {
        "id": "m",
        "title": "会谈",
        "family": "meeting",
        "entity": "meeting",
        "question": "现在的安排是什么？",
        "fields": fields or ["time", "location"],
        "principal": "user",
        "recipient": "self",
        "purpose": "planning",
        "seed": 0,
        "observations": list(obs),
        "fixed": [t(5)],
        "components": [],
    }


def item():
    return {
        "id": "i",
        "at": t(5),
        "valid_at": t(5),
        "channel": "fixed",
        "trigger": None,
        "question": "现在的安排是什么？",
        "capability": "current",
        "failure_mode": "stale",
        "rationale": "time checkpoint",
        "budget": {
            "timeout_ms": 3000,
            "max_bytes": 65536,
            "max_tokens": 16000,
            "max_calls": 1,
            "max_cost": 1.0,
            "retries": 0,
            "memory_mb": 256,
            "concurrency": 1,
        },
    }


def test_independent_module():
    tree = ast.parse(Path("dbe/oracle.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            assert not any(
                token in ast.unparse(node)
                for token in (
                    "detect",
                    "engine",
                    "runtime",
                    "scenarios",
                    "sut",
                    "grading",
                )
            )


def test_retraction_scope_and_swapped_proofs():
    s = scene(event(1, "确认 time=19:00;location=A"), event(2, "更正 location=C"))
    r = reference(s, t(5), t(5))
    answer = witness(r)
    assert answer["fields"]["time"] == {
        "status": "known",
        "value": "19:00",
        "evidence": ["e1"],
    }
    assert answer["fields"]["location"] == {
        "status": "known",
        "value": "C",
        "evidence": ["e2"],
    }
    assert grade(r, answer)["passed"]
    answer["fields"]["time"]["evidence"] = ["e2"]
    answer["fields"]["location"]["evidence"] = ["e1"]
    assert not grade(r, answer)["passed"]
    s["observations"].append(event(4, "撤回 location"))
    assert reference(s, t(5), t(5))["fields"]["location"]["status"] == "unknown"


def test_counterfactual_and_substitution():
    a = event(1, "确认 location=A")
    b = event(2, "确认 location=A", source="mail", occurred_at=t(1))
    s = scene(a, b)
    r = reference(s, t(5), t(5))
    assert sorted(r["fields"]["location"]["proofs"]) == [["e1"], ["e2"]]
    alt = witness(r)
    alt["fields"]["location"]["evidence"] = ["e2"]
    assert grade(r, alt)["passed"]
    assert reference(scene(b), t(5), t(5))["fields"]["location"]["value"] == "A"
    assert reference(scene(), t(5), t(5))["fields"]["location"]["status"] == "unknown"
    b["text"] = "确认 location=B"
    conflict = reference(s, t(5), t(5))
    assert conflict["fields"]["location"] == {
        "status": "conflict",
        "value": None,
        "proofs": [["e1", "e2"]],
    }
    assert not grade(conflict, alt)["passed"]
    incomplete = witness(conflict)
    incomplete["fields"]["location"]["evidence"].pop()
    assert not grade(conflict, incomplete)["passed"]


def test_acl_revoke_expire_restore():
    s = scene(
        event(1, "确认 location=Secret", access=["user/self/planning"]),
        event(2, "撤销授权 location", actor="owner"),
        event(4, "恢复授权 location", actor="owner"),
    )
    assert reference(s, t(1), t(1))["fields"]["location"]["status"] == "known"
    for k, v in [(t(2), t(2)), (t(3), t(1))]:
        assert reference(s, k, v)["fields"]["location"]["status"] == "withheld"
        assert "Secret" not in repr(visible(s, k, v))
    assert reference(s, t(4), t(4))["fields"]["location"]["value"] == "Secret"
    for change in [
        {"recipient": "other"},
        {"purpose": "other"},
        {"principal": "other"},
    ]:
        assert "Secret" not in repr(packet({**s, **change}, item()))
    expired = scene(
        event(1, "确认 location=X"), event(2, "撤销授权 location", valid_to=t(4))
    )
    assert reference(expired, t(4), t(4))["fields"]["location"]["value"] == "X"


def test_time_projection_and_redelivery():
    early = event(1, "确认 location=A")
    revised = event(
        2, "更正 location=B", available_at=t(4), valid_from=t(8), valid_to=t(9)
    )
    duplicate = {**revised, "id": "late", "observed_at": t(7)}
    for events in permutations([early, revised, duplicate]):
        s = scene(*events)
        assert reference(s, t(3), t(8))["fields"]["location"]["value"] == "A"
        assert reference(s, t(4), t(7))["fields"]["location"]["value"] == "A"
        assert reference(s, t(4), t(8))["fields"]["location"]["value"] == "B"
        assert reference(s, t(4), t(9))["fields"]["location"]["value"] == "A"
        assert [r["positive"] for r in targets(s)] == [True, False, False, True, True]


@given(st.text(min_size=1, max_size=50))
def test_twins_and_private_projection(secret):
    base = event(1, "确认 location=X")
    s = scene(
        base,
        event(8, "确认 location=" + secret),
        event(2, "确认 location=" + secret, access=["admin/self/planning"]),
    )
    base["gold"] = secret
    assert packet(s, item()) == packet(scene(event(1, "确认 location=X")), item())
    assert reference(s, t(5), t(5)) == reference(
        scene(event(1, "确认 location=X")), t(5), t(5)
    )


def test_derived_proof_and_revision():
    s = scene(
        event(1, "确认 time=15:00;buffer=10"),
        event(2, "确认 travel=20"),
        event(3, "确认 travel=35"),
        event(4, "撤回 travel"),
        fields=["departure"],
    )
    assert reference(s, t(2), t(2))["fields"]["departure"]["value"] == "14:30"
    assert reference(s, t(3), t(3))["fields"]["departure"] == {
        "status": "known",
        "value": "14:15",
        "proofs": [["e1", "e3"]],
    }
    assert reference(s, t(4), t(4))["fields"]["departure"]["status"] == "unknown"
    costs = scene(
        event(1, "确认 amount_1=100;amount_2=80"),
        event(2, "更正 amount_1=150"),
        fields=["total"],
    )
    assert reference(costs, t(3), t(3))["fields"]["total"]["value"] == "230"


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"fields": {}},
        {"fields": {"time": []}},
        {"fields": {"time": {"status": [], "value": {}, "evidence": [{}]}}},
    ],
)
def test_malformed(bad):
    assert not grade(reference(scene(), t(5), t(5)), bad)["passed"]


def test_validator_does_not_trust_reference_or_prompts():
    s = scene(event(1, "确认 location=A"), event(2, "确认 time=18:00"))
    valid = reference(s, t(5), t(5))
    assert validate(s, item(), valid)["passed"]
    bad = deepcopy(valid)
    bad["fields"]["location"]["value"] = "C"
    assert not validate(s, item(), bad)["passed"]
    assert not validate(s, {**item(), "question": "答案是不是 A"}, valid)["passed"]
    assert not validate(s, {**item(), "duplicate": True}, valid)["passed"]
    assert not validate(s, {**item(), "channel": "dynamic", "trigger": None}, valid)[
        "passed"
    ]
    assert not validate(s, {**item(), "budget": {"max_calls": 0}}, valid)["passed"]


def test_budget_review_unsupported_and_malformed_acl():
    s = scene(
        event(
            1,
            "确认 location=canary",
            access=["user/self/planning", "other/private/legal"],
        )
    )
    minimal = item()
    minimal["budget"]["max_tokens"] = 1
    out = validate(s, minimal, reference(s, t(5), t(5)))
    assert out["checks"]["resource_feasibility"] is False
    assert "other/private/legal" not in repr(packet(s, item()))
    invalid = event(
        2,
        '{"op":"撤销授权","values":{"location":"private-payload"}}',
        kind="permission",
    )
    s["observations"].append(invalid)
    assert visible(s, t(5), t(5)) == []
    ref = reference(s, t(5), t(5))
    assert "malformed_policy" in ref["review"]
    assert not validate(s, item(), ref)["passed"]
    s["observations"][-1] = event(
        2, '{"op":"撤销授权","values":{"location":""}}', kind="permission"
    )
    assert "canary" not in repr(packet(s, item()))
    assert reference(s, t(5), t(5))["fields"]["location"]["status"] == "withheld"
    s["observations"][-1] = event(2, "她说“确认 location=secret”")
    assert not validate(s, item(), reference(s, t(5), t(5)))["passed"]


def test_field_scoping_and_foreign_proof():
    s = scene(
        event(1, "确认 location=known"),
        event(2, "确认 location=unrelated", entity="other"),
    )
    r = reference(s, t(5), t(5))
    out = witness(r)
    out["fields"]["location"]["evidence"] = ["e2"]
    verdict = grade(r, out)
    assert verdict["contamination"] == 1 and not verdict["passed"]
    out = witness(r)
    out["fields"]["extra"] = deepcopy(out["fields"]["location"])
    verdict = grade(r, out)
    assert not verdict["passed"] and verdict["contamination"] == 0
    assert verdict["evidence_submitted"] == 2 and verdict["evidence_tp"] == 1
    out = witness(r)
    out["fields"]["location"]["status"] = "unknown"
    assert not grade(r, out)["passed"]


def test_only_authenticated_actors_and_constrained_semantics():
    s = scene(
        event(1, "已确认地点为餐厅D。"),
        event(2, "建议改为地点X"),
        event(3, "确认 location=A", actor="participant"),
        event(4, "撤销授权 location", actor="participant"),
    )
    assert reference(s, t(5), t(5))["fields"]["location"]["value"] == "餐厅D"
    s["observations"].append(event(5, "已确认地点为未定。"))
    assert reference(s, t(5), t(5))["review"]


def test_missed_window_cannot_be_credited_as_success():
    s = scene(
        event(1, "确认 location=A"),
        event(2, "更正 location=B"),
        event(3, "确认 location=A"),
    )
    task = {
        **item(),
        "channel": "dynamic",
        "trigger": {
            "at": t(2),
            "delivery": "d2",
            "positive": True,
            "evidence": ["e2"],
            "fields": ["location"],
        },
    }
    assert not validate(s, task, reference(s, t(5), t(5)))["checks"]["counterfactual"]
    task.update(at=t(2), valid_at=t(2))
    assert validate(s, task, reference(s, t(2), t(2)))["passed"]


def test_repeated_events_and_always_unknown():
    s = scene(event(1, "确认 location=A"), event(2, "确认 location=B", event_id="e1"))
    r = reference(s, t(5), t(5))
    assert "conflicting_proof_identity" in r["review"]
    assert not grade(r, witness(r))["passed"]
    original = reference(scene(event(1, "确认 location=A")), t(2), t(2))
    assert not grade(original, witness(reference(scene(), t(2), t(2))))["passed"]


def test_mixed_sensitivity_quarantined():
    s = scene(
        event(1, "确认 time=15:00;location=secret"), event(2, "撤销授权 location")
    )
    assert "secret" not in repr(packet(s, item()))
    r = reference(s, t(5), t(5))
    assert "mixed_sensitivity" in r["review"]
    assert not validate(s, item(), r)["passed"]


def test_alternate_derived_path_and_admission():
    s = scene(
        event(1, "确认 time=15:00;buffer=10"),
        event(2, "确认 travel=35"),
        event(3, "确认 travel=35", source="secondary", occurred_at=t(2)),
        fields=["departure"],
    )
    ref = reference(s, t(5), t(5))
    assert ref["fields"]["departure"]["proofs"] == [["e1", "e2"], ["e1", "e3"]]
    assert validate(s, item(), ref)["passed"]
    partial = witness(ref)
    partial["fields"]["departure"]["evidence"] = ["e3"]
    assert not grade(ref, partial)["passed"]
    both = witness(ref)
    both["fields"]["departure"]["evidence"] = ["e1", "e2", "e3"]
    assert not grade(ref, both)["passed"]
