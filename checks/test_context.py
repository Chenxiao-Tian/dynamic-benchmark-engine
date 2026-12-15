"""End-to-end tests use independent expectations, not UI labels as answer keys."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from dbe.api import create_app
from dbe.context import evaluate, prepare
from dbe.context_demo import fixture
from dbe.context_types import Demo, Preview, Task
from dbe.scenarios import _at

Row = dict[str, Any]
EXPECTED = {
    "breakfast": ("address", "东门取餐柜", {"budget", "flavor", "contact"}),
    "ride": ("pickup", "商场东门", {"car", "baggage", "riders"}),
    "fitness": ("minutes", "20", {"place", "noise", "partner"}),
    "shopping": ("size", "42", {"returns", "deadline", "width"}),
    "meeting": ("room", "会议室 B", {"organizer", "format", "agenda"}),
}


@pytest.mark.parametrize("scene", EXPECTED)
def test_replay(scene: str) -> None:
    def replay(variant: str, revoke: bool = False) -> Row:
        return evaluate(
            fixture(
                Demo.model_validate(
                    dict(scene=scene, variant=variant, revoke_before_delivery=revoke)
                )
            )
        )

    baseline = replay("base")
    correction = replay("update")
    switched = replay("switch")
    key, value, required = EXPECTED[scene]
    assert baseline["trigger"]["emit"] and correction["trigger"]["changed"] == [key]
    assert correction["delivery"][key] == value != baseline["delivery"][key]
    assert correction["reference"][key]["proofs"] == [["F9"]]
    assert set(switched["selected"]) == required
    assert set(switched["previous_required"]) != required
    for result in (baseline, correction, switched):
        assert result["status"] == "ready"
        assert set(result["delivery"]) == set(result["required"] + result["optional"])
        assert len({q["question"] for q in result["papers"]}) == 50
        assert sum(q["selected"] for q in result["papers"]) == 1
        assert sum(c["selected"] for c in result["packages"]) == 1
        assert not any(
            q["eligible"] for q in result["packages"] if q["id"] in ("C07", "C08")
        )
    late = replay("base", True)
    assert (
        not late["delivery"] and not late["reference"] and late["status"] == "blocked"
    )
    for v in ("revoke", "expired"):
        result = replay(v)
        assert not result["delivery"] and result["status"] == "abstain"
        assert all(not p["eligible"] for p in result["papers"])
    same = replay("noise")
    assert same["status"] == "unchanged" and not same["papers"]


def data() -> Row:
    return fixture(Demo()).model_dump()


def test_plan_independence_and_submission_order() -> None:
    r = data()
    before = prepare(Task.model_validate(r["task"]))
    r["expected_plan_id"] = before["decision_id"]
    x = evaluate(Preview.model_validate(r))
    r["candidates"].reverse()
    assert x == evaluate(Preview.model_validate(r))
    r["candidates"] = []
    y = evaluate(Preview.model_validate(r))
    assert y["papers"] == x["papers"] == before["papers"]
    assert y["status"] == "abstain"
    r["task"]["count"] = 3
    with pytest.raises(ValueError, match="plan"):
        evaluate(Preview.model_validate(r))


def test_login_is_not_a_goal() -> None:
    task = data()["task"]
    task.update(signal="login", previous_at=None, previous_brief=None, brief="")
    result = prepare(Task.model_validate(task))
    assert result["status"] == "clarify" and not result["papers"]
    task["brief"] = "我接下来只剩二十分钟可以锻炼了"
    result = prepare(Task.model_validate(task))
    assert result["selected"] == ["minutes"] and result["status"] == "waiting"
    task["brief"] = "我接下来只剩十分钟可以锻炼了"
    assert prepare(Task.model_validate(task))["status"] == "clarify"


def test_confirmed_instructions_override_nothing() -> None:
    r = data()
    spec = dict(
        source="app",
        confirmed_at=_at(365),
        required=["noise", "partner", "place"],
        forbidden=["equipment"],
    )
    r["task"].update(signal="task_start", requirements=spec)
    with pytest.raises(ValidationError):
        Preview.model_validate(r)
    r["task"]["brief"] = ""
    assert evaluate(Preview.model_validate(r))["status"] == "abstain"
    c = r["candidates"][4]
    del c["fields"]["equipment"]
    result = evaluate(Preview.model_validate(r))
    assert result["delivery"] == {"noise": "安静", "partner": "单人", "place": "家"}
    assert "弹力带" not in json.dumps(result, ensure_ascii=False)
    spec["expected"] = {"place": "健身房"}
    assert evaluate(Preview.model_validate(r))["status"] == "clarify"
    spec["required"].append("equipment")
    with pytest.raises(ValidationError):
        Preview.model_validate(r)


@pytest.mark.parametrize(
    "mutation",
    [
        "receiver",
        "principal",
        "entity",
        "purpose",
        "proof",
        "incorrect_extra",
        "unknown",
        "duplicates",
    ],
)
def test_all_fields_and_user_boundary(mutation: str) -> None:
    r = data()
    c = r["candidates"][5]
    r["candidates"] = [c]
    assert evaluate(Preview.model_validate(r))["status"] == "ready"
    if mutation == "proof":
        c["fields"]["minutes"]["evidence"] = ["F1"]
    elif mutation == "incorrect_extra":
        c["fields"]["partner"]["value"] = "双人"
    elif mutation == "unknown":
        c["fields"]["extra"] = c["fields"]["minutes"]
    elif mutation == "duplicates":
        c["fields"]["partner"]["evidence"] *= 2
    else:
        c["recipient" if mutation == "receiver" else mutation] = "other"
    result = evaluate(Preview.model_validate(r))
    assert result["status"] == "abstain" and not result["delivery"]


def test_same_value_new_evidence_and_expiry() -> None:
    r = data()
    change = r["task"]["observations"][-1]
    change["text"] = "更正 minutes=45"
    planned = prepare(Task.model_validate(r["task"]))
    assert planned["trigger"]["emit"] and planned["reference"]["minutes"]["proofs"] == [
        ["F9"]
    ]
    r = data()
    r["task"]["observations"][1]["valid_to"] = r["recheck_at"]
    result = evaluate(Preview.model_validate(r))
    assert result["status"] == "blocked" and not result["delivery"]


def test_redaction_even_on_no_winner_and_unrelated_withdrawal() -> None:
    r = fixture(Demo(revoke_before_delivery=True)).model_dump()
    r["updates"] = r["updates"][4:5]
    result = evaluate(Preview.model_validate(r))
    assert result["status"] == "ready"
    assert "安静" not in json.dumps(result, ensure_ascii=False)
    r["candidates"] = []
    r["updates"] = fixture(Demo(revoke_before_delivery=True)).model_dump()["updates"]
    result = evaluate(Preview.model_validate(r))
    assert not result["reference"] and not result["delivery"]
    assert all(not x["value"] and not x["before"] for x in result["facts"])


def test_alternate_audience_and_future_observations() -> None:
    r = data()
    task = Task.model_validate(r["task"])
    reference = prepare(task)
    for o in r["task"]["observations"]:
        o["access"] = ["other/fitness/workout"]
    isolated = prepare(Task.model_validate(r["task"]))
    assert isolated["status"] == "unchanged" and not isolated["papers"]
    assert not any(x["value"] for x in isolated["facts"])
    r["task"]["signal"] = "task_start"
    assert prepare(Task.model_validate(r["task"]))["status"] == "abstain"
    r = data()
    r["task"]["observations"].extend(
        fixture(Demo(revoke_before_delivery=True)).model_dump()["updates"]
    )
    assert prepare(Task.model_validate(r["task"])) == reference
    assert evaluate(Preview.model_validate(r))["status"] == "blocked"


def test_reviewer_routes_and_no_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens = {
        "a" * 32: dict(tenant="tenant", role="viewer"),
        "b" * 32: dict(tenant="tenant", role="reviewer"),
    }
    monkeypatch.setenv("DBE_DATABASE", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("DBE_SEED", "0")
    monkeypatch.setenv("DBE_WORKER", "0")
    monkeypatch.setenv("DBE_TOKENS", json.dumps(tokens))
    with TestClient(create_app()) as client:
        path = "/api/v1/context/"
        assert client.get(path + "catalog").status_code == 401
        client.headers["Authorization"] = "Bearer " + "a" * 32
        assert client.get(path + "catalog").status_code == 403
        for name in ("demo", "plan", "preview", "feedback"):
            assert client.post(path + name, json={}).status_code == 403
        client.headers["Authorization"] = "Bearer " + "b" * 32
        r = data()
        assert len(client.get(path + "catalog").json()["scenes"]) == 5
        assert client.post(path + "demo", json={}).json()["status"] == "ready"
        first = client.post(path + "plan", json=r["task"])
        assert first.status_code == 200
        r["expected_plan_id"] = first.json()["decision_id"]
        assert (
            client.post(path + "preview", json=r).json()["delivery"]["minutes"] == "20"
        )
        r["task"]["observations"][0]["access"] = ["*"]
        response = client.post(path + "preview", json=r)
        assert response.status_code == 422 and "弹力带" not in response.text
        feedback = client.post(
            path + "feedback",
            json={
                "records": [
                    {
                        "id": "A",
                        "required": ["minutes"],
                        "forbidden": ["steps"],
                        "trial": {
                            "status": "delivered",
                            "paper": ["minutes"],
                            "fields": ["minutes"],
                            "success": True,
                        },
                        "control": {"status": "abstain"},
                    }
                ]
            },
        )
        assert feedback.json()["paired"]["mean_delta"] == 1.2
        assert not client.get("/api/v1/bootstrap").json()["audit"]


def test_submitted_papers_independent_then_bonus_only() -> None:
    r = data()
    needs = ["minutes", "place", "equipment"]
    r["task"]["proposals"] = [
        {"id": "A", "fields": needs},
        {"id": "B", "fields": needs, "bonus": ["format"]},
        {"id": "C", "fields": needs + ["format"]},
        {"id": "D", "fields": needs, "question": "查询鞋子的价格与尺码"},
        {"id": "E", "fields": ["minutes", "place"]},
    ]
    value = evaluate(Preview.model_validate(r))
    assert value["papers"][0]["id"] == "B"
    assert value["delivery"]["format"] == "分组提示"
    assert "鞋子" not in json.dumps(value, ensure_ascii=False)
    assert {q["id"] for q in value["papers"] if q["eligible"]} == {"A", "B"}
    r["task"]["proposals"].reverse()
    r["candidates"] = [r["candidates"][1]]
    other = evaluate(Preview.model_validate(r))
    assert other["plan_id"] == value["plan_id"]
    assert set(other["delivery"]) == set(needs)
    r["task"]["proposals"] = r["task"]["proposals"][:3]
    assert evaluate(Preview.model_validate(r))["status"] == "abstain"


def test_gym_value_contradiction() -> None:
    r = data()
    r["task"].update(brief="我要在健身房练，今天必须用哑铃。", signal="task_start")
    result = evaluate(Preview.model_validate(r))
    assert result["status"] == "clarify" and not result["delivery"]


def test_profile_switch_does_not_inherit_prior_data() -> None:
    r = data()
    r["task"]["scene"] = "shopping"
    with pytest.raises(ValidationError):
        Preview.model_validate(r)
    r = data()
    r["task"].update(signal="goal", previous_brief="我是一个人，在家锻炼。")
    assert evaluate(Preview.model_validate(r))["trigger"]["action"] == "重新组卷"


@pytest.mark.parametrize("scene", EXPECTED)
def test_operator_can_correct_dimensions_but_never_grant_access(scene: str) -> None:
    key, value, _ = EXPECTED[scene]
    data = dict(scene=scene, confirmed={key: "required"})
    demo = Demo.model_validate(data)
    confirmed = fixture(demo)
    normal = fixture(Demo.model_validate(dict(scene=scene)))
    assert confirmed.candidates == normal.candidates
    assert confirmed.task.observations == normal.task.observations
    r = evaluate(confirmed)
    assert r["interpretation"] == "confirmed"
    assert r["delivery"] == {key: value}
    assert r["plan_id"] != evaluate(normal)["plan_id"]
    for edit in (
        {"variant": "expired"},
        {"variant": "revoke"},
        {"revoke_before_delivery": True},
    ):
        blocked = evaluate(fixture(Demo.model_validate(dict(data, **edit))))
        assert blocked["status"] in {"blocked", "abstain"} and not blocked["delivery"]


def test_confirmed_dimensions_are_unambiguous_and_bound_to_profile() -> None:
    for bad in [
        dict(confirmed={}),
        dict(confirmed={"minutes": "optional"}),
        dict(confirmed={"minutes": "required"}, brief="另有条件"),
        dict(confirmed={"pickup": "required"}),
        dict(confirmed={"minutes": "required", "place": "other"}),
    ]:
        with pytest.raises(ValidationError):
            Demo.model_validate(bad)
    spec = dict(
        minutes="required", place="ignore", equipment="optional", noise="forbidden"
    )
    one = evaluate(fixture(Demo.model_validate(dict(confirmed=spec))))
    two = evaluate(
        fixture(Demo.model_validate(dict(confirmed=dict(reversed(list(spec.items()))))))
    )
    assert one == two
    assert one["delivery"] == {"minutes": "20", "equipment": "弹力带"}
    assert one["forbidden"] == ["noise"]
    assert not any("noise" in c["fields"] and c["eligible"] for c in one["packages"])
