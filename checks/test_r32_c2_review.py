"""C2 R3.2 developer regressions. These examples are not a blinded evaluation."""

from typing import Any

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Paper, Requirements, Task
from dbe.paper_review import review
from dbe.requirement_review import inspect_goal


def sample(brief: str, scene: SceneName = "ride") -> Task:
    return fixture(Demo(brief=brief, scene=scene, variant="base")).task


def assess(task: Task, *papers: Paper) -> dict[str, Any]:
    return review(task, inspect_goal(task), list(papers))


@pytest.mark.parametrize(
    ("scene", "brief", "hard", "extra", "ban"),
    [
        (
            "ride",
            "查从哪里出发、下车点和几点抵达，另要核对谁同行和带几件箱子，车型看情况，车费别往外说。",
            ["pickup", "destination", "arrive", "baggage", "riders"],
            ["car"],
            ["budget"],
        ),
        (
            "ride",
            "必需上车地点、到达地址、到站时限，若方便附带车型和同行人数，费用不准看",
            ["pickup", "destination", "arrive"],
            ["car", "riders"],
            ["budget"],
        ),
        (
            "ride",
            "请核对接驾地点、目的站、到达期限。优先看看车辆档次，撤回行李的授权。",
            ["pickup", "destination", "arrive"],
            ["car"],
            ["baggage"],
        ),
        (
            "ride",
            "查询路线偏好、同乘人数和随身物品，若方便看看车资，禁止向商家共享目的地。",
            ["baggage", "riders", "route"],
            ["budget"],
            ["destination"],
        ),
        (
            "ride",
            "确认乘员、后备箱和车款，最好附加路径，不要把上车点告诉其他人。",
            ["car", "baggage", "riders"],
            ["route"],
            ["pickup"],
        ),
        (
            "breakfast",
            "查收餐点、送达时限与饮品用奶，取货方式看情况，不要共享发票信息",
            ["address", "milk", "deadline"],
            ["contact"],
            ["invoice"],
        ),
        (
            "meeting",
            "核对会场、开场时间和谁召集，若方便注明议事顺序，别将资料发给他人",
            ["room", "start", "organizer"],
            ["agenda"],
            ["material"],
        ),
        (
            "shopping",
            "需核对鞋码、交货期以及鞋宽，最好附上价位，停止共享厂牌",
            ["size", "deadline", "width"],
            ["budget"],
            ["brand"],
        ),
        (
            "fitness",
            "在家独练，必须安静，尽量有弹力带，撤销对可用时长的授权",
            ["place", "noise", "partner"],
            ["equipment"],
            ["minutes"],
        ),
    ],
)
def test_scope_and_each_single_omission(
    scene: SceneName, brief: str, hard: list[str], extra: list[str], ban: list[str]
) -> None:
    task = sample(brief, scene)
    audit = inspect_goal(task)
    assert (audit.required, audit.optional, audit.forbidden, audit.unclear) == (
        hard,
        extra,
        ban,
        [],
    )
    papers = [
        Paper(id="omit" + key, fields=[k for k in hard if k != key]) for key in hard
    ]
    papers += [
        Paper(id="promoted", fields=hard + extra),
        Paper(id="forbidden", fields=hard, bonus=ban),
    ]
    denied = assess(task, *papers)
    assert denied["status"] == "abstain" and denied["reference"] == {}
    full = Paper(id="whole", fields=hard, bonus=extra)
    plan = assess(task, *papers, full)
    assert plan["paper_id"] == "whole"
    reasons = {r["id"]: r["issues"] for r in plan["papers"]}
    for key in hard:
        assert reasons["omit" + key]["missing"] == [key]
    assert reasons["promoted"]["promoted"] == extra
    assert reasons["forbidden"]["forbidden"] == ban
    assert plan["plan_id"] == assess(task, full)["plan_id"]


@pytest.mark.parametrize(
    ("scene", "brief", "values"),
    [
        (
            "ride",
            "从商场北门去南站，十二点三刻到，四十块钱，标准车，一位乘客，一个登机箱，不能走收费路段",
            {
                "pickup": "商场北门",
                "destination": "南站",
                "arrive": "12:45",
                "budget": "40 元",
                "car": "标准车",
                "baggage": "一个登机箱",
                "riders": "1 人",
                "route": "避开收费路段",
            },
        ),
        (
            "ride",
            "去南站，乘车人数从两位更正为一位，最晚中午十二点四十五分到",
            {"destination": "南站", "riders": "1 人", "arrive": "12:45"},
        ),
        (
            "ride",
            "上次有两位乘客，今天我自己去南站，预算４０元",
            {"destination": "南站", "riders": "1 人", "budget": "40 元"},
        ),
        (
            "ride",
            "出发点为商场北门，到达时间先写12:50，纠正为12:45",
            {"pickup": "商场北门", "arrive": "12:45"},
        ),
        (
            "breakfast",
            "公司前台，喝燕麦奶，八点四十五到，预算四十五块，自取，备注请勿按门铃",
            {
                "address": "公司前台",
                "milk": "燕麦奶",
                "deadline": "08:45",
                "budget": "45 元",
                "note": "请勿按门铃",
                "contact": "自取",
            },
        ),
        (
            "meeting",
            "上午十点半，会议室A，季度评审三十分钟，需现场，主持人是项目负责人",
            {
                "room": "会议室 A",
                "start": "10:30",
                "topic": "季度评审",
                "duration": "30 分钟",
                "format": "现场",
                "organizer": "项目负责人",
            },
        ),
        (
            "shopping",
            "四十一码跑鞋，预算五百元，宽楦，星期五前到货",
            {
                "size": "41",
                "budget": "500 元",
                "item": "跑鞋",
                "deadline": "周五前",
                "width": "宽楦",
            },
        ),
        (
            "fitness",
            "在家，一刻钟改为三刻钟，独自练",
            {"minutes": "45", "place": "家", "partner": "单人"},
        ),
    ],
)
def test_positive_values_require_current_evidence(
    scene: SceneName, brief: str, values: dict[str, str]
) -> None:
    t = sample(brief, scene)
    a = inspect_goal(t)
    assert a.expected == values and not a.unclear
    paper = Paper(id="complete", fields=list(values))
    plan = assess(t, paper)
    assert plan["status"] == "waiting"
    for key, expected in values.items():
        altered = t.model_copy(deep=True)
        record = next(o for o in altered.observations if f"{key}=" in o.text)
        record.text = f"确认 {key}=other"
        assert expected == plan["reference"][key]["value"]
        result = assess(altered, paper)
        assert result["status"] == "clarify" and not result["reference"]


@pytest.mark.parametrize(
    ("scene", "brief"),
    [
        ("ride", "去南站，必须能放儿童座椅"),
        ("ride", "去南站且必须能带自行车"),
        ("ride", "去南站，出发时间也核对"),
        ("ride", "去南站，十二点三刻接我"),
        ("ride", "去南站，出发点在商场南门"),
        ("ride", "核实上车点，目的地不是南站"),
        ("ride", "查上车地点，不能去南站"),
        ("ride", "去南站，不能用标准车"),
        ("ride", "查上车点，禁止拼车"),
        ("ride", "查上车点，目的地为未知地点"),
        ("ride", "上车点，必须经停某处"),
        ("ride", "上车点，我不带行李"),
        ("ride", "上车点，十一个登机箱"),
        ("ride", "去南站，乘车人数一位再加一位"),
        ("ride", "查上车点，人数两位"),
        ("ride", "去南站，费用上限40.5元"),
        ("ride", "去南站，车费四十美元"),
        ("ride", "去南站，费用上限三十至四十元"),
        ("ride", "去南站，１２：９９到"),
        ("ride", "去南站，25点到"),
        ("ride", "去南站，12:45:00到"),
        ("ride", "去南站，12:45之前到"),
        ("ride", "去南站，最晚十二点半到"),
        ("ride", "去南站，必须走收费路段"),
        ("ride", "去南站，别绕开收费路段"),
        ("breakfast", "送至公司前台，最晚八点半"),
        ("breakfast", "送去公司前台，不要燕麦奶"),
        ("breakfast", "自取，发票为纸质票"),
        ("breakfast", "收餐点，牛奶过敏"),
        ("shopping", "核实品牌，必须是美码41码"),
        ("shopping", "查价位，四十至四十一码"),
        ("shopping", "买跑鞋，四十一码半"),
        ("shopping", "买跑鞋，必须周四前到货"),
        ("shopping", "买跑鞋，价格上限三百元"),
        ("shopping", "买跑鞋，不要灰色"),
        ("shopping", "买跑鞋，必须包邮"),
        ("meeting", "查主持人，下午三点半开始"),
        ("meeting", "核对会议室和参会名单"),
        ("meeting", "会议室 A，会议一个半小时"),
        ("fitness", "在家练一个半小时"),
        ("fitness", "居家，必须二十至四十五分钟"),
    ],
)
def test_incomplete_or_contradictory_constraints_block_even_a_matching_paper(
    scene: SceneName, brief: str
) -> None:
    t = sample(brief, scene)
    a = inspect_goal(t)
    assert a.unclear, a
    p = assess(t, Paper(id="all", fields=a.required))
    assert p["status"] == "clarify" and not p["selected"] and not p["reference"]


@pytest.mark.parametrize(
    "veto",
    [
        "撤回对车费的授权",
        "停止共享费用",
        "别把预算告诉司机",
        "不再授权车费",
        "车费别透露",
        "车费保密",
        "费用别往外说",
    ],
)
def test_veto_is_not_cancelled_by_correction(veto: str) -> None:
    short = sample(f"查询目的地，{veto}")
    assert inspect_goal(short).forbidden == ["budget"]
    a = sample(f"查询目的地，{veto}，现在车费更正为40元")
    g = inspect_goal(a)
    assert "budget" in g.unclear and "budget" in g.forbidden
    assert assess(a, Paper(id="short", fields=["destination"]))["status"] == "clarify"


def test_historical_correction_preserves_only_still_applicable_requirements() -> None:
    t = fixture(
        Demo(scene="ride", variant="switch", brief="人数改为一位，其他照旧")
    ).task
    assert t.previous_at
    t.previous_brief = None
    t.previous_requirements = Requirements(
        source="operator",
        confirmed_at=t.previous_at,
        required=["riders", "destination"],
        forbidden=["budget"],
        expected={"riders": "2 人", "destination": "南站"},
    )
    g = inspect_goal(t)
    assert not g.unclear and g.expected == {"riders": "1 人", "destination": "南站"}
    assert g.forbidden == ["budget"]
    t.brief = "查预算和人数，其他照旧"
    assert "budget" in inspect_goal(t).unclear


def test_duplicate_rubrics_do_not_manufacture_choice_or_change_the_winner() -> None:
    t = sample("查目的地，最好核实车型和人数")
    top = Paper(id="A", fields=["destination"], bonus=["car", "riders"])
    duplicate = Paper(id="B", fields=["destination"], bonus=["riders", "car"])
    runner = Paper(id="C", fields=["destination"], bonus=["car"])
    veto = Paper(id="D", fields=["riders", "destination"])
    initial = assess(t, top)
    assert initial["stats"]["comparison"]["decision"] == "only_eligible_rubric"
    compared = assess(t, runner, veto, duplicate, top)
    info = compared["stats"]["comparison"]
    assert initial["plan_id"] == compared["plan_id"]
    assert info == {
        "winner": "A",
        "alternative": "C",
        "margin": 1,
        "decision": "higher_score",
        "distinct_eligible": 2,
        "duplicate_eligible": 1,
        "delta": {"coverage": 0, "preference": 2, "redundancy": 0, "verification": -1},
    }
    tied = assess(t, runner, Paper(id="E", fields=["destination"], bonus=["riders"]))
    assert tied["stats"]["comparison"]["decision"] == "stable_tie_break"
    assert tied["stats"]["comparison"]["margin"] == 0
