"""Semantic perturbations for the independent R3.3 checklist."""

from typing import cast

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_types import Demo, Paper, Task
from dbe.paper_review import review
from dbe.requirement_review import inspect_goal


def task(scene: SceneName, brief: str) -> Task:
    return fixture(
        Demo(scene=scene, brief=brief, variant="base"), include_candidates=False
    ).task


@pytest.mark.parametrize(
    ("role", "form"),
    [
        ("required", "{}不能遗漏"),
        ("required", "{}请勿忽略"),
        ("required", "不许跳过{}"),
        ("required", "{}千万别省略"),
        ("required", "{}一定要核实清楚"),
        ("forbidden", "{}这栏不许调取"),
        ("forbidden", "{}请勿检索"),
        ("forbidden", "{}信息不要索取"),
        ("forbidden", "{}请不要调阅"),
        ("forbidden", "{}这项不要读取"),
        ("forbidden", "{}不允许读取"),
        ("optional", "有{}的话顺带给我"),
        ("optional", "{}查得到就带上"),
        ("optional", "恰好能看到{}就附上"),
        ("optional", "{}没有也可以"),
        ("optional", "{}不强求"),
        ("optional", "手上有{}才捎带上"),
        ("optional", "{}如果查不到就算了"),
    ],
)
def test_role_composition(role: str, form: str) -> None:
    for scene, profile in PROFILES.items():
        for field, label in profile.labels.items():
            first = next(k for k in profile.labels if k != field)
            text = "请确认" + profile.labels[first] + "。" + form.format(label)
            g = inspect_goal(task(cast(SceneName, scene), text))
            assert (
                not g.unclear and first in g.required and field in getattr(g, role)
            ), (text, g)
            assert set(g.required + g.optional + g.forbidden) == {first, field}
            assert not g.expected, (text, g)


@pytest.mark.parametrize(
    ("scene", "text", "fields"),
    [
        (
            "breakfast",
            "骑手应该把餐送至何处？用何种方式交给我？",
            ["address", "contact"],
        ),
        ("breakfast", "确认送餐地址和怎么取餐", ["address", "contact"]),
        ("breakfast", "送餐时间和取餐方法，一个也不能漏", ["deadline", "contact"]),
        ("breakfast", "问问早餐何时能拿到，以及交给我的方式", ["deadline", "contact"]),
        (
            "breakfast",
            "请问我还有多少钱可以买早饭，餐从哪里拿？",
            ["address", "budget"],
        ),
        ("ride", "去哪儿接人", ["pickup"]),
        ("ride", "去哪个地方接我", ["pickup"]),
        ("ride", "终点在哪里，司机要从哪接乘客", ["pickup", "destination"]),
        ("ride", "核对上车点和目的地，请别漏掉任意一项", ["pickup", "destination"]),
        ("fitness", "可以给我预留多久，手上有什么工具？", ["minutes", "equipment"]),
        (
            "fitness",
            "训练能安排多少时间，需要几人，能用哪些运动用具？",
            ["minutes", "equipment", "partner"],
        ),
        ("shopping", "看看商品属于哪一类，颜色和脚掌宽度", ["item", "color", "width"]),
        ("shopping", "我穿多大，买什么，退货条件是什么", ["size", "item", "returns"]),
        (
            "meeting",
            "谁主持、几点开始、占用多少时间？",
            ["start", "duration", "organizer"],
        ),
    ],
)
def test_indirect_questions_cover_each_requested_field(
    scene: SceneName, text: str, fields: list[str]
) -> None:
    t = task(scene, text)
    g = inspect_goal(t)
    assert g.required == fields and not g.unclear, g
    full = review(t, g, [Paper(id="complete", fields=fields)])
    assert full["status"] == "waiting" and set(full["reference"]) == set(fields)
    if len(fields) > 1:
        for omit in fields:
            rejected = review(
                t, g, [Paper(id="partial", fields=[k for k in fields if k != omit])]
            )
            assert rejected["status"] == "abstain" and not rejected["reference"]


@pytest.mark.parametrize(
    "text",
    [
        "查价格，品牌如果查不到就算了",
        "请核实价格，品牌能查到就附带，品牌没有也可以",
        "查价格，品牌是附加项，品牌没有也行",
    ],
)
def test_no_promotion_of_optional_preference(text: str) -> None:
    t = task("shopping", text)
    g = inspect_goal(t)
    assert g.required == ["budget"] and g.optional == ["brand"], g
    p = review(
        t,
        g,
        [
            Paper(id="hard", fields=["budget", "brand"]),
            Paper(id="plain", fields=["budget"]),
        ],
    )
    assert p["paper_id"] == "plain"
    assert p["papers"][1]["issues"]["promoted"] == ["brand"]


@pytest.mark.parametrize(
    "brief",
    [
        "品牌和尺码二选一。",
        "只核实退换条件或只看价格。",
        "尺码等我确认之后再说，先不要给结果。",
        "查颜色，以及还有哪些面料可选？",
        "核实价格，不要调取品牌，后来又要确认品牌。",
    ],
)
def test_no_freeze_on_pending_or_unresolved_scope(brief: str) -> None:
    t = task("shopping", brief)
    g = inspect_goal(t)
    assert g.unclear
    p = review(t, g, [Paper(id="proposal", fields=g.required or ["brand"])])
    assert p["status"] == "clarify" and not p["reference"]
