"""Synthetic metamorphic checks of B and C1, without importing C2 or F."""

import json
from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Task
from dbe.goal_interpreter import interpret
from dbe.paper_builder import describe, propose
from dbe.r3_contract import Goal
from dbe.task_trigger import decide


def sample(scene: SceneName, text: str) -> Task:
    return fixture(Demo(scene=scene, variant="base", brief=text)).task


def compare(old: str, new: str, scene: SceneName = "fitness") -> dict[str, Any]:
    prior = interpret(sample(scene, old))
    task = fixture(Demo(scene=scene, variant="switch", brief=new)).task
    task.previous_brief = old
    goal = interpret(task)
    assert not prior.unclear and not goal.unclear
    # Hold the second reader constant to isolate the dependency under test.
    independent = Goal(required=goal.required)
    return decide(task, goal, independent, prior, independent)


@pytest.mark.parametrize("swap", [True, False])
def test_disagreement_is_not_an_election(swap: bool) -> None:
    task = sample("ride", "确认上车点和行李")
    a = Goal(required=["pickup", "baggage"])
    b = Goal(required=["pickup"], optional=["baggage"])
    result = decide(task, a, b) if swap else decide(task, b, a)
    assert result["action"] == "clarify" and result["reason"] == "conflict"
    assert result["requirement_conflict"] == ["baggage"]
    assert not result["emit"] and result["invalidate"]


def test_one_veto_cannot_be_relaxed_by_a_second_reader() -> None:
    task = sample("ride", "确认上车点，别分享行李信息")
    a = Goal(required=["pickup"], forbidden=["baggage"])
    b = Goal(required=["pickup"], optional=["baggage"])
    assert decide(task, a, b)["denied"] == ["baggage"]
    assert decide(task, b, a)["denied"] == ["baggage"]


SEMANTIC_PAIRS: list[tuple[SceneName, str, str, str]] = [
    ("fitness", "居家训练，最好用阻力带", "在家练，最好有弹力带", "skip"),
    ("fitness", "在家练，最好用哑铃", "在家练，最好用弹力带", "replan"),
    ("fitness", "在家练，不超过一小时", "在家练，不超过五十分钟", "replan"),
    ("fitness", "在家练，至少半小时", "居家练，至少30分钟", "skip"),
    ("fitness", "在家练，不用哑铃", "在家练，不用杠铃", "replan"),
    ("ride", "确认上车点，最好是快车", "确认上车点，最好是专车", "replan"),
    ("shopping", "选购跑鞋，偏好灰色", "选购跑鞋，偏好黑色", "replan"),
    ("breakfast", "核对地址，尽量少糖", "核对地址，尽量无糖", "replan"),
    ("meeting", "确认会议室，最好线上", "确认会议室，最好线下", "replan"),
]


@pytest.mark.parametrize(("scene", "old", "new", "action"), SEMANTIC_PAIRS)
def test_semantic_changes(scene: SceneName, old: str, new: str, action: str) -> None:
    result = compare(old, new, scene)
    assert result["action"] == action
    if action == "replan":
        assert "constraints" in result["goal_changes"]
    assert old not in json.dumps(result, ensure_ascii=False)
    assert new not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize(
    ("scene", "text", "hard", "soft", "denied"),
    [
        (
            "ride",
            "问清起点、终点和最迟几点到，车型可选",
            ["pickup", "destination", "arrive"],
            ["car"],
            [],
        ),
        (
            "ride",
            "确认在哪里接我和去哪里，只有我一人，带登机箱",
            ["pickup", "destination", "baggage", "riders"],
            [],
            [],
        ),
        (
            "ride",
            "上车点、下车点、人数、走哪条路，别查询车费",
            ["pickup", "destination", "riders", "route"],
            [],
            ["budget"],
        ),
        (
            "ride",
            "核对乘客人数和行李，最好能避开收费路段",
            ["baggage", "riders"],
            ["route"],
            [],
        ),
        (
            "ride",
            "先确认车型和乘车人数，行李不必查",
            ["car", "riders"],
            [],
            ["baggage"],
        ),
        (
            "ride",
            "查一下出发地、目的地，十二点四十五分到",
            ["pickup", "destination", "arrive"],
            [],
            [],
        ),
        (
            "breakfast",
            "核对送餐地址和08:45送达，最好少糖，别查发票",
            ["address", "deadline"],
            ["flavor"],
            ["invoice"],
        ),
        (
            "shopping",
            "买跑鞋，四十一码，能退换，最好灰色",
            ["size", "item", "returns"],
            ["color"],
            [],
        ),
        (
            "meeting",
            "核对会场、10:30开会、谁主持和会议资料",
            ["room", "start", "organizer", "material"],
            [],
            [],
        ),
    ],
)
def test_compositions(
    scene: SceneName, text: str, hard: list[str], soft: list[str], denied: list[str]
) -> None:
    task = sample(scene, text)
    goal = interpret(task)
    assert (goal.required, goal.optional, goal.forbidden, goal.unclear) == (
        hard,
        soft,
        denied,
        [],
    )
    papers = propose(task, goal)
    assert all(p.fields == hard and not set(denied) & set(p.bonus) for p in papers)
    assert len(papers) == 2 ** len(soft)


@pytest.mark.parametrize(
    ("scene", "text", "field"),
    [
        ("ride", "确认上车点，两位乘客", "riders"),
        ("ride", "查目的地和行李，共2个人", "riders"),
        ("ride", "核对起点，我们三人", "riders"),
        ("ride", "核对上车点，乘车人数从一人改成两位", "riders"),
        ("ride", "查上车点，车费三十块", "budget"),
        ("ride", "查上车点，12:15到", "arrive"),
        ("ride", "查上车点，必须专车", "car"),
        ("ride", "查上车点，不能带行李", "baggage"),
        ("ride", "核对行李，去机场", "destination"),
        ("ride", "核对人数，目的地改到西站", "destination"),
        ("ride", "查目的地，最迟十二点半到", "arrive"),
        ("ride", "查目的地，25:70到", "arrive"),
        ("ride", "查上车点，人数2至3人", "riders"),
        ("shopping", "查尺码，必须黑色", "color"),
        ("shopping", "核对鞋码，预算低于500元", "budget"),
        ("breakfast", "查送餐地址，必须无糖", "flavor"),
        ("meeting", "核对开始时间，改成线上会议", "format"),
    ],
)
def test_unsupported_or_wrong_explicit_values_are_not_silently_dropped(
    scene: SceneName, text: str, field: str
) -> None:
    task = sample(scene, text)
    goal = interpret(task)
    assert field in goal.unclear
    assert not propose(task, goal)


@pytest.mark.parametrize(
    ("scene", "text", "field", "wanted"),
    [
        ("breakfast", "核对地址，八点四十五分送达", "deadline", "08:45"),
        ("ride", "查目的地，十二点四十五到", "arrive", "12:45"),
        ("ride", "确认上车点，只有一位乘客", "riders", "1 人"),
        ("ride", "查上车点，车费四十块", "budget", "40 元"),
        ("shopping", "请查价格，四十一码", "size", "41"),
        ("meeting", "请核对会场，十点半开会", "start", "10:30"),
    ],
)
def test_same_meaning_different_notation(
    scene: SceneName, text: str, field: str, wanted: str
) -> None:
    task = sample(scene, text)
    goal = interpret(task)
    assert not goal.unclear and goal.expected[field] == wanted
    assert wanted not in (propose(task, goal)[0].question or "")


@pytest.mark.parametrize(
    ("scene", "text", "field"),
    [
        ("ride", "查上车点，最好是两位", "riders"),
        ("ride", "核对目的地，最好是专车", "car"),
        ("shopping", "买跑鞋，最好黑色", "color"),
        ("breakfast", "核对地址，尽量无糖", "flavor"),
        ("meeting", "查会议室，最好线上", "format"),
        ("fitness", "在家练，最好不超过20分钟", "minutes"),
    ],
)
def test_unavailable_wishes_are_never_paper_bonuses(
    scene: SceneName, text: str, field: str
) -> None:
    task = sample(scene, text)
    goal = interpret(task)
    assert not goal.unclear and goal.optional == [field]
    papers = propose(task, goal)
    assert len(papers) == 1 and not papers[0].bonus
    assert describe(task, goal, papers)["unmatched_preferences"] == [field]


def test_literal_goals_follow_scope_and_expiry() -> None:
    task = sample("ride", "确认上车点、乘车人数和行李")
    same = task.model_copy(deep=True)
    same.principal = "other"
    a = decide(task, interpret(task), interpret(task))
    b = decide(same, interpret(same), interpret(same))
    assert a["action"] == "start" and b["action"] == "clarify"
    assert a["snapshot_id"] != b["snapshot_id"]
    off = fixture(Demo(scene="ride", variant="revoke")).task
    assert decide(off, interpret(off), Goal(required=["riders"]))["action"] == "stop"


@pytest.mark.parametrize(
    ("scene", "text", "hard", "expected"),
    [
        (
            "ride",
            "从商场北门到南站，最晚12:45到，带一个登机箱",
            ["pickup", "destination", "arrive", "baggage"],
            {"pickup": "商场北门", "destination": "南站"},
        ),
        (
            "ride",
            "查上车点和目的地改为南站",
            ["pickup", "destination"],
            {"destination": "南站"},
        ),
        ("ride", "查行李，乘车人数改成1", ["baggage", "riders"], {"riders": "1 人"}),
        (
            "ride",
            "查人数，车费不超过五十元，乘车人数为一位",
            ["budget", "riders"],
            {"riders": "1 人"},
        ),
        (
            "meeting",
            "会议室A开会，十点半开始",
            ["room", "start"],
            {"room": "会议室 A", "start": "10:30"},
        ),
        (
            "breakfast",
            "送到公司前台，八点四十五之前送到",
            ["address", "deadline"],
            {"address": "公司前台"},
        ),
        (
            "shopping",
            "请核对尺码，周五前到货",
            ["size", "deadline"],
            {"deadline": "周五前"},
        ),
        (
            "fitness",
            "在家从半小时改成45分钟",
            ["minutes", "place"],
            {"minutes": "45", "place": "家"},
        ),
    ],
)
def test_correction_preserves_other_hard_fields_and_time_context(
    scene: SceneName, text: str, hard: list[str], expected: dict[str, str]
) -> None:
    g = interpret(sample(scene, text))
    assert not g.unclear and g.required == hard
    assert expected.items() <= g.expected.items()


@pytest.mark.parametrize(
    ("scene", "text", "field"),
    [
        ("ride", "从商场南门去南站", "pickup"),
        ("ride", "查上车点，出发时间12:45", "arrive"),
        ("ride", "核对上车点，需要两件行李", "baggage"),
        ("ride", "查行李，人数改成3", "riders"),
        ("ride", "确认目的地和人数，12:45上车", "arrive"),
        ("ride", "查目的地，车费改为30", "budget"),
        ("ride", "核对上车点，十点至十三点到", "arrive"),
        ("breakfast", "送到商场前台，核对用奶", "address"),
        ("meeting", "核对议题，明天十点半开会", "start"),
        ("meeting", "会议室B开会，核对时长", "room"),
        ("meeting", "核对议题，10:30结束", "start"),
        ("shopping", "确认尺寸，价格改成400", "budget"),
        ("shopping", "查品牌，周四前到货", "deadline"),
    ],
)
def test_contradictory_or_unsupported_value_is_not_an_implicit_match(
    scene: SceneName, text: str, field: str
) -> None:
    g = interpret(sample(scene, text))
    assert field in g.unclear


@pytest.mark.parametrize(
    ("text", "veto"),
    [
        ("查目的地，别再看我的车费", ["budget"]),
        ("核对车型，不要使用上车点和人数", ["pickup", "riders"]),
        ("核对车型，不要传出行李信息", ["baggage"]),
        ("核对车型，别再用我的出发地", ["pickup"]),
    ],
)
def test_named_business_data_can_be_withdrawn(text: str, veto: list[str]) -> None:
    g = interpret(sample("ride", text))
    assert g.forbidden == veto
    assert set(veto).isdisjoint(g.required + g.optional)


@pytest.mark.parametrize(
    ("scene", "text", "hard", "denied"),
    [
        (
            "breakfast",
            "查早餐往哪儿送、最迟几点必须送到、牛奶种类",
            ["address", "milk", "deadline"],
            [],
        ),
        (
            "breakfast",
            "先弄清送到哪、要哪款奶、什么时候得送到",
            ["address", "milk", "deadline"],
            [],
        ),
        (
            "breakfast",
            "核对收餐地址、牛奶和配送时限",
            ["address", "milk", "deadline"],
            [],
        ),
        ("shopping", "查一下鞋码和能不能退", ["size", "returns"], []),
        ("shopping", "选跑鞋，问清是否可以退换货", ["item", "returns"], []),
        ("shopping", "要跑鞋，售后能退吗", ["item", "returns"], []),
        (
            "meeting",
            "问清在哪儿开会、谁主持，不要去查看文档",
            ["room", "organizer"],
            ["material"],
        ),
        ("meeting", "确定会议在哪里开，别再去翻我的会议材料", ["room"], ["material"]),
        (
            "meeting",
            "确认开会的地方和几点开，不去查询议程",
            ["room", "start"],
            ["agenda"],
        ),
    ],
)
def test_verification_questions_are_not_positive_value_constraints(
    scene: SceneName, text: str, hard: list[str], denied: list[str]
) -> None:
    goal = interpret(sample(scene, text))
    expected = {"item": "跑鞋"} if "跑鞋" in text else {}
    assert (goal.required, goal.forbidden, goal.unclear, goal.expected) == (
        hard,
        denied,
        [],
        expected,
    )


@pytest.mark.parametrize(
    "text",
    ["核对送餐地址，指定牛奶", "送到公司前台，必须用牛奶", "查地址，牛奶是硬性要求"],
)
def test_explicit_milk_request_still_needs_matching_evidence(text: str) -> None:
    goal = interpret(sample("breakfast", text))
    assert goal.expected.get("milk") == "牛奶"
    assert "milk" in goal.unclear


@pytest.mark.parametrize("limit", [1, 2, 50])
def test_diagnostic_distinguishes_budget_from_natural_diversity(limit: int) -> None:
    task = fixture(
        Demo(
            variant="base",
            count=limit,
            confirmed={
                "place": "required",
                "mode": "optional",
                "minutes": "optional",
                "noise": "optional",
                "partner": "optional",
                "equipment": "optional",
                "format": "optional",
                "focus": "optional",
            },
        )
    ).task
    goal = interpret(task)
    drafts = propose(task, goal)
    info = describe(task, goal, drafts)
    assert info["budget"] == limit
    assert info["distinct_possible"] == 128 and info["generated"] == limit
    assert info["truncated"] and info["untested_combinations"] == 128 - limit
    assert info["hard_variants"] == 1
    assert info["duplicate_count"] == 0
    assert len(drafts[0].bonus) == 7
    task = sample("ride", "请核对车型和路线，最好带上车费")
    drafts = propose(task, interpret(task))
    info = describe(task, interpret(task), drafts)
    assert not info["truncated"] and info["untested_combinations"] == 0
    assert (info["generated"], info["distinct_possible"]) == (2, 2)


def test_value_free_diagnostics_separate_inapplicable_bonuses() -> None:
    task = sample("fitness", "在家训练，最好使用哑铃，尽量分组提示")
    goal = interpret(task)
    drafts = propose(task, goal)
    info = describe(task, goal, drafts)
    assert info["unmatched_preferences"] == ["equipment"]
    assert info["eligible_preferences"] == ["format"]
    assert [r["weight"] for r in info["rules"] if r["key"] == "equipment"] == [0]
    assert "哑铃" not in json.dumps(info, ensure_ascii=False)
