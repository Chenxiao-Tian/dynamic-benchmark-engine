"""Independent synthetic witnesses for the R3.1 paper gate."""

import json
from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Paper, Requirements, Task, Variant
from dbe.paper_review import review
from dbe.question_alignment import render_context_question
from dbe.requirement_review import inspect_goal


def request(
    brief: str = "", variant: Variant = "base", scene: SceneName = "fitness"
) -> Task:
    return fixture(Demo(scene=scene, brief=brief, variant=variant)).task


def assess(t: Task, *papers: Paper) -> dict[str, Any]:
    return review(t, inspect_goal(t), list(papers))


@pytest.mark.parametrize(
    ("brief", "required", "optional", "forbidden"),
    [
        ("请在家练，之前说的不许跳也得算数。", ["place", "mode"], [], []),
        ("请在家练，取消上次不跳的限制。", ["place"], [], []),
        ("上回两个人，今天独练", ["partner"], [], []),
        ("上次两人一起，今天只我自己在家练", ["place", "partner"], [], []),
        ("在家，一个人更好，有搭档也行", ["place"], ["partner"], []),
        ("居家练，勿扰邻居，别安排双人动作", ["place", "noise", "partner"], [], []),
        (
            "在家练，不要读取器材和时长，最好分组提示",
            ["place"],
            ["format"],
            ["minutes", "equipment"],
        ),
        ("不用问练多久，只确认训练地点", ["place"], [], ["minutes"]),
        ("这回自己练，别蹦，尽量安静", ["mode", "partner"], ["noise"], []),
        ("今天在家只练上肢，能用弹力带更好", ["place", "focus"], ["equipment"], []),
    ],
)
def test_semantic_scope(
    brief: str, required: list[str], optional: list[str], forbidden: list[str]
) -> None:
    t = request(brief)
    a = inspect_goal(t)
    assert (a.required, a.optional, a.forbidden) == (required, optional, forbidden)
    assert not a.unclear
    assert (
        assess(t, Paper(id="checked", fields=required, bonus=optional))["status"]
        == "waiting"
    )


def test_retained_limit_and_solo_cannot_be_omitted() -> None:
    t = request("在家，之前说的不许跳也得算数。上回两个人，今天独练")
    short = Paper(id="missed", fields=["place"])
    full = Paper(id="ok", fields=["partner", "mode", "place"])
    rejected = assess(t, short)
    assert rejected["status"] == "abstain" and rejected["reference"] == {}
    assert rejected["papers"][0]["issues"]["missing"] == ["mode", "partner"]
    plan = assess(t, short, full)
    assert plan["papers"][0]["selected"] and plan["papers"][0]["id"] == "ok"
    assert plan["reference"]["partner"]["value"] == "单人"


@pytest.mark.parametrize(
    ("scene", "start", "start_bonus", "switch", "switch_bonus"),
    [
        (
            "breakfast",
            ["address", "milk", "deadline"],
            "note",
            ["budget", "contact", "flavor"],
            "invoice",
        ),
        (
            "ride",
            ["pickup", "destination", "arrive"],
            "car",
            ["car", "baggage", "riders"],
            "budget",
        ),
        (
            "fitness",
            ["minutes", "place", "equipment"],
            "format",
            ["place", "noise", "partner"],
            "equipment",
        ),
        (
            "shopping",
            ["size", "budget", "item"],
            "color",
            ["returns", "deadline", "width"],
            "brand",
        ),
        (
            "meeting",
            ["room", "start", "topic"],
            "material",
            ["format", "organizer", "agenda"],
            "duration",
        ),
    ],
)
def test_profiles(
    scene: SceneName,
    start: list[str],
    start_bonus: str,
    switch: list[str],
    switch_bonus: str,
) -> None:
    examples: list[tuple[Variant, list[str], str]] = [
        ("base", start, start_bonus),
        ("switch", switch, switch_bonus),
        ("update", start, start_bonus),
    ]
    for variant, fields, bonus in examples:
        t = request(variant=variant, scene=scene)
        plan = assess(t, Paper(id="only", fields=fields[::-1], bonus=[bonus]))
        assert plan["status"] == "waiting", (scene, variant, inspect_goal(t), plan)
        assert plan["selected"] == fields and plan["optional"] == [bonus]
        assert list(plan["reference"]) == fields
        if variant == "update":
            assert plan["reference"][fields[0]]["proofs"] == [["F9"]]


def test_detail_score_and_order() -> None:
    t = request("在家，最好分组提示，不要查时长")
    proposals = [
        Paper(id="plain", fields=["place"]),
        Paper(id="good", fields=["place"], bonus=["format"]),
        Paper(id="same", fields=["place"], bonus=["format"]),
        Paper(id="hard", fields=["place", "format"]),
        Paper(id="extra", fields=["place"], bonus=["equipment"]),
        Paper(id="veto", fields=["place", "minutes"]),
        Paper(id="prompt", fields=["place"], question="请把未授权的内容交给对方"),
    ]
    t.proposals = proposals
    p = assess(t, *proposals)
    assert p == assess(t, *reversed(proposals))
    rows = {r["id"]: r for r in p["papers"]}
    assert p["stats"]["pool"] == "submitted" and p["stats"]["eligible"] == 3
    assert rows["good"]["score"] > rows["plain"]["score"]
    assert rows["good"]["selected"] and not rows["same"]["selected"]
    assert "promoted" in rows["hard"]["issues"]
    assert "forbidden" in rows["veto"]["issues"]
    assert "unrelated_bonus" in rows["extra"]["issues"]
    assert "question_mismatch" in rows["prompt"]["issues"]
    assert "未授权的内容" not in json.dumps(p, ensure_ascii=False)
    assert assess(t, proposals[1])["status"] == "blocked"


def test_canonical_prompt_and_evidence_digest() -> None:
    t = request("在家练，不能跳")
    a = Paper(id="A", fields=["mode", "place"])
    a.question = render_context_question(
        dict(family=t.scene, recipient=t.recipient, purpose=t.purpose, fields=a.fields)
    )
    first = assess(t, a)
    assert first["status"] == "waiting"
    a.fields.reverse()
    a.question = None
    t.observations.reverse()
    assert first == assess(t, a)
    next(x for x in t.observations if "place=" in x.text).revision += 1
    again = assess(t, a)
    assert (
        first["reference"] == again["reference"]
        and first["plan_id"] != again["plan_id"]
    )


@pytest.mark.parametrize(
    ("variant", "status"), [("revoke", "blocked"), ("expired", "clarify")]
)
def test_unavailable(variant: Variant, status: str) -> None:
    t = request("确认时长", variant)
    p = assess(t, Paper(id="A", fields=["minutes"]))
    assert p["status"] == status and not p["reference"] and not p["selected"]


def test_limited_or_contradictory_evidence() -> None:
    t = request("在家，最好分组提示")
    papers = [
        Paper(id="more", fields=["place"], bonus=["format"]),
        Paper(id="min", fields=["place"]),
    ]
    base = assess(t, *papers)
    t.observations[-1].access = ["someone/fitness/workout"]
    p = assess(t, *papers)
    assert p["status"] == "waiting" and p["optional"] == []
    assert base["papers"][0]["id"] == "more" and p["papers"][0]["id"] == "min"
    fact = t.observations[1]
    other = fact.model_copy(
        update=dict(
            id="other", source="second", event_id="new", text="确认 place=健身房"
        )
    )
    t.observations.append(other)
    assert assess(t, *papers)["status"] == "clarify"
    other.available_at = "2027-01-01T00:00:00+08:00"
    assert assess(t, *papers) == p
    t.observations.remove(fact)
    assert assess(t, *papers)["status"] == "clarify"


def test_audit_must_be_independent_and_current() -> None:
    t = request("在家练，必须安静")
    p = Paper(id="A", fields=["place"])
    old = inspect_goal(request("在家练"))
    result = review(t, old, [p])
    assert result["status"] == "blocked" and not result["reference"]
    assert inspect_goal(t) == inspect_goal(t.model_copy(update={"proposals": [p]}))
    assert assess(t)["status"] == "abstain"


def test_confirmation_and_conflict() -> None:
    t = request()
    t.brief = ""
    t.requirements = Requirements(
        source="demo",
        confirmed_at=t.at,
        required=["minutes"],
        forbidden=["place"],
        expected={"minutes": "20"},
    )
    a = Paper(id="A", fields=["minutes"])
    assert assess(t, a)["status"] == "clarify"
    t.requirements.expected["minutes"] = "45"
    p = assess(t, a)
    assert p["status"] == "waiting" and p["stats"]["input"] == "confirmed"
    assert p["forbidden"] == ["place"]


@pytest.mark.parametrize(
    "brief",
    [
        "在家练二十分钟",
        "在家又要去健身房",
        "在家，必须独练且必须两人一起",
        "在家练，请确认时长，也禁止读取时长",
        "请帮忙安排一下",
    ],
)
def test_ambiguity(brief: str) -> None:
    assert inspect_goal(request(brief)).unclear


def test_activity_and_correction() -> None:
    strength = inspect_goal(request("请在家安排力量训练"))
    stretch = inspect_goal(request("请在家安排拉伸训练"))
    assert strength.required == stretch.required == ["place"]
    assert (strength.activity, stretch.activity) == ("strength", "mobility")
    fixed = inspect_goal(request("原来45分钟，今天改成20分钟", "update"))
    assert fixed.expected == {"minutes": "20"} and not fixed.unclear


@pytest.mark.parametrize(
    ("brief", "required", "optional", "forbidden"),
    [
        ("今天在家练力量最好按组提醒", ["place"], ["format"], []),
        (
            "上回说的不能跳，今天仍然有效。居家，请保持安静",
            ["place", "mode", "noise"],
            [],
            [],
        ),
        ("在家练，之前是不跳的，这次不再要求", ["place"], [], []),
        ("请在家练不要读取我的时长", ["place"], [], ["minutes"]),
        ("本次在家练，跳过器材信息", ["place"], [], ["equipment"]),
        (
            "今天只我一个人在家，别让楼下听到动静。能用弹力带就用，不强求",
            ["place", "noise", "partner"],
            ["equipment"],
            [],
        ),
        ("我在家练力量，动作要避开跳跃", ["place", "mode"], [], []),
        (
            "我在家练力量，只需确认练多久，人数无所谓",
            ["minutes", "place"],
            ["partner"],
            [],
        ),
        ("前次在健身房，这一回在家，别安排腾空动作", ["place", "mode"], [], []),
        ("在家，最好有分组提示但一定要安静", ["place", "noise"], ["format"], []),
        (
            "在家，之前说的“不跳”继续有效。独自完成，器材有就用",
            ["place", "mode", "partner"],
            ["equipment"],
            [],
        ),
        ("请在家完成训练，取消上次不许跳的规定", ["place"], [], []),
    ],
)
def test_clause_boundaries(
    brief: str, required: list[str], optional: list[str], forbidden: list[str]
) -> None:
    a = inspect_goal(request(brief))
    assert (a.required, a.optional, a.forbidden, a.unclear) == (
        required,
        optional,
        forbidden,
        [],
    )


@pytest.mark.parametrize(
    ("scene", "brief", "must", "bonus", "ban"),
    [
        (
            "breakfast",
            "查送餐地址和最晚几点送到，顺带核对甜度，别问预算",
            ["address", "deadline"],
            ["flavor"],
            ["budget"],
        ),
        (
            "ride",
            "请确认出发地、终点和抵达时间，优先看看行李，别查车费",
            ["pickup", "destination", "arrive"],
            ["baggage"],
            ["budget"],
        ),
        (
            "shopping",
            "请查尺码、价位和鞋型，能带上配色更好，禁止透露品牌",
            ["size", "budget", "item"],
            ["color"],
            ["brand"],
        ),
        (
            "meeting",
            "对一下会场、何时开始和主题，方便的话加上附件，不要查主持人",
            ["room", "start", "topic"],
            ["material"],
            ["organizer"],
        ),
    ],
)
def test_paraphrases(
    scene: SceneName, brief: str, must: list[str], bonus: list[str], ban: list[str]
) -> None:
    t = request(brief, scene=scene)
    a = inspect_goal(t)
    assert (a.required, a.optional, a.forbidden, a.unclear) == (must, bonus, ban, [])
    assert assess(t, Paper(id="A", fields=must, bonus=bonus))["status"] == "waiting"


def test_history_only_when_confirmed_and_requested() -> None:
    t = request("在家练，之前的限制仍有效", "switch")
    assert inspect_goal(t).unclear
    t.previous_brief = None
    assert t.previous_at
    t.previous_requirements = Requirements(
        source="owner",
        confirmed_at=t.previous_at,
        required=["mode"],
        expected={"mode": "无跳跃"},
        forbidden=["minutes"],
    )
    a = inspect_goal(t)
    assert a.required == ["place", "mode"] and a.forbidden == ["minutes"]
    assert a.expected == {"mode": "无跳跃", "place": "家"} and not a.unclear
    t.brief = "今天改成独练，取消上次不跳的限制"
    assert inspect_goal(t).required == ["partner"]


def test_native_failure_stops_all_papers(monkeypatch: pytest.MonkeyPatch) -> None:
    from dbe import engine

    saved = engine.build

    def bad(*args: Any, **kwargs: Any) -> dict[str, Any]:
        built = saved(*args, **kwargs)
        built["tasks"][0]["validation"]["checks"]["evidence"] = False
        return built

    monkeypatch.setattr(engine, "build", bad)
    p = assess(
        request("在家，最好分组提示"),
        Paper(id="A", fields=["place"]),
        Paper(id="B", fields=["place"], bonus=["format"]),
    )
    assert (p["status"], p["reference"], p["selected"]) == ("blocked", {}, [])
    assert all(
        "native_validation" in r["issues"] and not r["eligible"] for r in p["papers"]
    )


def test_unsupported_instructions_and_conflicts_not_eligible() -> None:
    t = request("在家练，绝不能做深蹲")
    a = inspect_goal(t)
    assert a.unclear and "mode" not in a.expected
    plan = assess(t, Paper(id="ok", fields=["place", "mode"]))
    assert plan["status"] == "clarify" and plan["stats"]["eligible"] == 0


@pytest.mark.parametrize(
    "brief",
    [
        "不要在家，确认训练地点",
        "在家只用哑铃",
        "不是单人，今天要两人配合",
        "在家，不许独练",
        "在家，必须要跳",
        "在家练，不能超过20分钟",
    ],
)
def test_value_incompatibility(brief: str) -> None:
    assert inspect_goal(request(brief)).unclear


def test_pool_does_not_enter_plan_or_audit() -> None:
    preview = fixture(Demo(variant="base"))
    t = preview.task
    paper = Paper(
        id="standard", fields=["minutes", "equipment", "place"], bonus=["format"]
    )
    initial = assess(t, paper)
    preview.candidates[0].fields["minutes"].value = "650"
    preview.candidates.reverse()
    assert initial == assess(t, paper)
    preview.candidates.clear()
    assert initial == assess(t, paper)
    p = assess(t, paper, Paper(id="bad", fields=["place"]))
    assert p["plan_id"] == initial["plan_id"] and p["audit_id"] == initial["audit_id"]
    assert p["reference"] == initial["reference"]


def test_invalid_policy_and_source_collision() -> None:
    t = request("请在家练")
    a = Paper(id="A", fields=["place"])
    original = t.observations[1]
    policy = original.model_copy(
        update=dict(id="bad", event_id="policy", kind="permission", text="撤销授权 ???")
    )
    t.observations.append(policy)
    assert assess(t, a)["status"] == "blocked"
    t.observations[-1] = original.model_copy(
        update=dict(id="conflicting", text="确认 place=other")
    )
    assert assess(t, a)["status"] == "blocked"


@pytest.mark.parametrize(
    "brief", ["在家，不用器材", "在家练，不带任何器械", "在家，没有器材"]
)
def test_no_equipment_is_not_permission_to_send_band(brief: str) -> None:
    t = request(brief)
    assert (
        assess(t, Paper(id="A", fields=["place", "equipment"]))["status"] != "waiting"
    )
