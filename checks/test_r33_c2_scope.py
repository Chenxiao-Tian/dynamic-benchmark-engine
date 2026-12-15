"""Independent scope checks for grouped requests and unsupported items."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Paper, Task
from dbe.paper_review import review
from dbe.requirement_review import inspect_goal


def request(scene: SceneName, text: str) -> Task:
    return fixture(
        Demo(scene=scene, brief=text, variant="base"), include_candidates=False
    ).task


@pytest.mark.parametrize(
    ("scene", "text"),
    [
        ("breakfast", "请核对交接方式和配送员电话号码。"),
        ("breakfast", "收货地址要查，记得还要手机尾号。"),
        ("ride", "请查车型、车辆牌照号和目的地。"),
        ("ride", "司机的姓名和车型都得确认。"),
        ("fitness", "时长和训练地点，三项都要。"),
        ("fitness", "请查健身时长、饮水习惯和可用器材。"),
        ("shopping", "请核对促销折扣和尺码。"),
        ("shopping", "找出品牌以及发货仓库。"),
        ("meeting", "议题和谁主持？来宾名单也给我。"),
        ("meeting", "请核实会议室与投影设备。"),
        ("meeting", "我还没决定是线上还是到场。"),
        ("ride", "查车型，别看车费，后来又要核对车费。"),
        ("breakfast", "核对地点。我记得是西区食堂。"),
    ],
)
def test_unresolved_scope_must_not_freeze_a_subset(scene: SceneName, text: str) -> None:
    t = request(scene, text)
    g = inspect_goal(t)
    assert g.unclear, g
    p = review(t, g, [Paper(id="partial", fields=g.required or ["format"])])
    assert p["status"] == "clarify" and not p["reference"]


@pytest.mark.parametrize(
    ("scene", "text", "fields", "bonus"),
    [
        ("shopping", "我记得打算买双鞋，帮我核实品类和码数。", ["size", "item"], []),
        (
            "shopping",
            "买什么类型，穿几码，什么配色？三项都要。",
            ["size", "item", "color"],
            [],
        ),
        ("shopping", "配色放一边，先查鞋楦和价格。", ["budget", "width"], []),
        ("shopping", "看看鞋码，品牌能提供就提供。", ["size"], ["brand"]),
        ("ride", "最初想看车费。现在不用了，改查终点。", ["destination"], []),
        ("ride", "从哪里出发，几点能到？", ["pickup", "arrive"], []),
        ("fitness", "器材我自己挑，查可用时长就行。", ["minutes"], []),
        ("fitness", "核实动作限制与参与人数，两项都要。", ["mode", "partner"], []),
        ("meeting", "线上还是到场？会议多长时间？", ["duration", "format"], []),
        ("meeting", "请查会议室和参会形式。", ["room", "format"], []),
    ],
)
def test_exact_revised_checklist(
    scene: SceneName, text: str, fields: list[str], bonus: list[str]
) -> None:
    t = request(scene, text)
    g = inspect_goal(t)
    assert g.required == fields and g.optional == bonus and not g.unclear, g
    p = review(t, g, [Paper(id="full", fields=fields, bonus=bonus)])
    assert p["status"] == "waiting"
