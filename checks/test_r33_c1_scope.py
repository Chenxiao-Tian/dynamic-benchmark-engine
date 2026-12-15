"""Post-disclosure tests for coordination, cardinality and scope revision."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo
from dbe.goal_interpreter import interpret
from dbe.paper_builder import propose
from probes.final_lang import HOLD, ITEMS


@pytest.mark.parametrize(
    ("scene", "kind", "hard", "bonus", "denied", "text"),
    [(s, *r) for s, rows in ITEMS.items() for r in rows],
)
def test_disclosed_scope(
    scene: SceneName, kind: str, hard: str, bonus: str, denied: str, text: str
) -> None:
    t = fixture(Demo(scene=scene, variant="base", brief=text)).task
    g = interpret(t)
    if kind in HOLD:
        assert g.unclear and not propose(t, g)
    else:
        assert not g.unclear
        assert set(g.required) == set(hard.split())
        assert set(g.optional) == set(bonus.split())
        assert set(g.forbidden) == set(denied.split())


@pytest.mark.parametrize(
    ("scene", "first", "missing"),
    [
        ("fitness", "器材", "力量评分"),
        ("ride", "目的地", "车辆编号"),
        ("shopping", "价格", "仓库编号"),
        ("meeting", "议题", "签到二维码"),
        ("breakfast", "口味", "订单取餐码"),
    ],
)
@pytest.mark.parametrize(
    "formatting",
    [
        "核对{a}与{b}，这两项都要。",
        "必须查{b}和{a}，缺一不可。",
        "请确认{a}、{b}。两条齐全才能答复。",
        "把{a}和{b}全部找齐，少一个就停。",
    ],
)
def test_partial_parse_never_meets_joint_mandate(
    scene: SceneName, first: str, missing: str, formatting: str
) -> None:
    t = fixture(
        Demo(scene=scene, variant="base", brief=formatting.format(a=first, b=missing))
    ).task
    g = interpret(t)
    assert g.unclear and not propose(t, g)


@pytest.mark.parametrize(
    "text",
    [
        "记得挑一双鞋，帮忙查一下品类和尺码。",
        "我记得要买双鞋，具体品类和尺码再帮我对一遍。",
        "想买一双鞋，先核对类型和鞋码。",
    ],
)
def test_purchase_is_not_a_literal_value(text: str) -> None:
    g = interpret(fixture(Demo(scene="shopping", variant="base", brief=text)).task)
    assert not g.unclear and not g.expected and set(g.required) == {"size", "item"}


def test_revision_preserves_veto_and_pause() -> None:
    t = fixture(
        Demo(scene="ride", variant="base", brief="查人数。别查车费。改为只核对车型。")
    ).task
    g = interpret(t)
    assert g.required == ["car"] and g.forbidden == ["budget"]
    t.brief += "先别出结果。"
    assert not propose(t, interpret(t))
