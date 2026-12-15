"""Development contrasts for local request scope and follow-up evidence."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Paper
from dbe.paper_review import review
from dbe.requirement_review import inspect_goal


@pytest.mark.parametrize(
    ("scene", "text", "must", "extra", "denied"),
    [
        (
            "breakfast",
            "先查送餐地点。送餐备注这条，暂时不允许你访问。",
            ["address"],
            [],
            ["note"],
        ),
        (
            "breakfast",
            "把送餐地点给我就好，交接方式有记录就带上。",
            ["address"],
            ["contact"],
            [],
        ),
        (
            "breakfast",
            "原本说要核对地点，现在也要看看预算。两项都要。",
            ["address", "budget"],
            [],
            [],
        ),
        ("ride", "哪接我？最后去哪里？", ["pickup", "destination"], [], []),
        ("ride", "核实车型和人数，这两项都不能少。", ["car", "riders"], [], []),
        (
            "ride",
            "查车型，预算如果方便查的话也告诉我，不是必填。",
            ["car"],
            ["budget"],
            [],
        ),
        ("ride", "路线现在不用了，改看车型。", ["car"], [], []),
        ("ride", "先查预算。路线这一项，未经允许不准查看。", ["budget"], [], ["route"]),
        ("fitness", "确认能用什么练和可用时长。", ["minutes", "equipment"], [], []),
        (
            "fitness",
            "为了上课只查器材，动作限制方便查的话给我。",
            ["equipment"],
            ["mode"],
            [],
        ),
        ("fitness", "指的是提示方式，核实一下。", ["format"], [], []),
        ("shopping", "购买之前看看平时穿几码、脚是宽是窄。", ["size", "width"], [], []),
        ("shopping", "核实品牌，这一项取消，改查配色。", ["color"], [], []),
        ("meeting", "核实议题。文件没获批，你不能读取。", ["topic"], [], ["material"]),
        ("meeting", "核实的是参会方式，顺带看时长。", ["format"], ["duration"], []),
        ("meeting", "查开会时间，我印象中是10:30，日程不同就问我。", ["start"], [], []),
    ],
)
def test_reference_and_qualification(
    scene: SceneName, text: str, must: list[str], extra: list[str], denied: list[str]
) -> None:
    t = fixture(
        Demo(scene=scene, variant="base", brief=text), include_candidates=False
    ).task
    g = inspect_goal(t)
    assert (g.required, g.optional, g.forbidden, g.unclear) == (
        must,
        extra,
        denied,
        [],
    ), g
    plan = review(t, g, [Paper(id="test", fields=must, bonus=extra)])
    assert plan["status"] == "waiting"


@pytest.mark.parametrize(
    ("scene", "text"),
    [
        ("breakfast", "查地址。我记得是工业园北门，冲突了问我。"),
        ("ride", "查车型。印象中是商务车。"),
        ("fitness", "查训练时长。我印象里是75分钟。"),
        ("shopping", "查脚宽还是鞋码我还不确定。"),
        ("meeting", "先想想是开会时间还是开多久，先问我。"),
        ("meeting", "核对开会时间，我记得是下午两点。"),
        ("ride", "确认车型。不过我现在不同意调取任何信息。"),
        ("breakfast", "先查用奶。我还没得到授权，所有资料都先别查。"),
        ("shopping", "确认鞋码和价格，你不能访问。"),
    ],
)
def test_stop_without_key(scene: SceneName, text: str) -> None:
    t = fixture(
        Demo(scene=scene, variant="base", brief=text), include_candidates=False
    ).task
    g = inspect_goal(t)
    assert g.unclear
    p = review(t, g, [Paper(id="test", fields=g.required or ["budget"])])
    assert not p["reference"] and p["status"] == "clarify"


@pytest.mark.parametrize(
    "fragment", ["有多少行李", "要携带多少行李", "带多少行李", "这次有多少行李要带"]
)
def test_question_quantifier_is_not_a_preference(fragment: str) -> None:
    t = fixture(
        Demo(
            variant="base",
            scene="ride",
            brief=f"在哪上车？去哪？几个人？{fragment}？预算别读取",
        ),
        include_candidates=False,
    ).task
    g = inspect_goal(t)
    assert set(g.required) == {"pickup", "destination", "riders", "baggage"}
    assert not g.optional and not g.unclear and g.forbidden == ["budget"]
    plan = review(t, g, [Paper(id="short", fields=["pickup", "destination", "riders"])])
    assert plan["status"] == "abstain"
