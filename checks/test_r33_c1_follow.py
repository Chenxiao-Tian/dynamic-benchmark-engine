"""Second development pass after the original language assessment was frozen."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Task
from dbe.goal_interpreter import interpret
from dbe.paper_builder import propose
from probes.fresh33 import CASES


def task(scene: SceneName, text: str) -> Task:
    return fixture(Demo(scene=scene, variant="base", brief=text, count=1)).task


@pytest.mark.parametrize(
    ("scene", "text", "hard", "bonus", "deny"),
    [(s, *r) for s, rows in CASES.items() for r in rows],
)
def test_disclosed_first_pass(
    scene: SceneName, text: str, hard: str, bonus: str, deny: str
) -> None:
    t = task(scene, text)
    g = interpret(t)
    if hard in {"?", "!"}:
        assert g.unclear and not propose(t, g)
        return
    assert not g.unclear
    assert set(g.required) == set(hard.split())
    assert set(g.optional) == set(bonus.split())
    assert set(g.forbidden) == set(deny.split())


@pytest.mark.parametrize(
    ("scene", "dimension", "field", "good", "bad"),
    [
        ("breakfast", "送餐地址", "address", "公司前台", "街心花园"),
        ("ride", "终点", "destination", "南站", "北站"),
        ("fitness", "可用时间", "minutes", "45分钟", "15分钟"),
        ("meeting", "开始时间", "start", "10:30", "11:30"),
        ("shopping", "鞋码", "size", "41码", "39码"),
    ],
)
@pytest.mark.parametrize(
    "condition",
    ["如果档案不一致，再问我确认", "记录不符合就先问我", "核实不一致时先找我确认"],
)
def test_recalled_constraint_is_never_evidence(
    scene: SceneName, dimension: str, field: str, good: str, bad: str, condition: str
) -> None:
    t = task(scene, f"核对{dimension}。我记得是{good}，{condition}。")
    g = interpret(t)
    assert not g.unclear and g.required == [field] and field in g.expected
    t.brief = t.brief.replace(good, bad)
    assert interpret(t).unclear
    t.brief = t.brief.replace(bad, good) + "先等我确认。"
    assert interpret(t).unclear


@pytest.mark.parametrize(
    ("scene", "primary", "extra", "first", "second"),
    [
        ("breakfast", "甜度", "发票", "flavor", "invoice"),
        ("meeting", "会议室", "资料", "room", "material"),
        ("ride", "乘车人数", "行李", "riders", "baggage"),
        ("shopping", "鞋码", "颜色", "size", "color"),
        ("fitness", "部位", "器材", "focus", "equipment"),
    ],
)
@pytest.mark.parametrize(
    "expression",
    [
        "{x}暂时不需要核对了，改查{y}",
        "刚才想看{x}，现在也要查{y}，两项一起确认",
        "请查{x}。{y}这部分，暂时不允许你访问",
        "核对{x}，{y}有资料就带上，缺了也没关系",
    ],
)
def test_adjust_one_dimension(
    scene: SceneName, primary: str, extra: str, first: str, second: str, expression: str
) -> None:
    g = interpret(task(scene, expression.format(x=primary, y=extra)))
    assert not g.unclear
    if "改查" in expression:
        assert g.required == [second] and not g.optional
    elif "两项" in expression:
        assert set(g.required) == {first, second}
    elif "允许" in expression:
        assert g.required == [first] and g.forbidden == [second]
    else:
        assert g.required == [first] and g.optional == [second]


@pytest.mark.parametrize(
    "term",
    [
        "随身带多少行李",
        "行李有多少",
        "乘客要带多少行李",
        "带多少行李箱",
        "查一下件数，带多少行李",
    ],
)
def test_asking_about_quantity_is_not_a_preference(term: str) -> None:
    t = task("ride", "核对起点和目的地，一共几位，" + term + "？车费请保密。")
    g = interpret(t)
    assert not g.unclear and not g.optional and g.forbidden == ["budget"]
    assert set(g.required) == {"pickup", "destination", "riders", "baggage"}
    assert "baggage" in propose(t, g)[0].fields


@pytest.mark.parametrize(
    "extra", ["没有也不要紧", "最好能看到", "可选", "有记录就加上"]
)
def test_express_wishes_on_quantity_stay_optional(extra: str) -> None:
    g = interpret(task("ride", "核对车型，带多少行李" + extra))
    assert g.required == ["car"] and g.optional == ["baggage"]


@pytest.mark.parametrize(
    "text",
    [
        "确认开始时间。日程不一致就请先问我",
        "核对参会方式和开始时间，我记得是10:30，记录不同先问我",
        "确认开始时间。我印象中是上午，记录有误就先问我。",
        "确认开始时间。我记得是10:30，不过我还没确定。记录不一样就先问我。",
        "确认开始时间。我记得是10:30，如果记录不一样就先问我。等我通知。",
    ],
)
def test_ambiguous_anchors_cannot_disable_pause(text: str) -> None:
    t = task("meeting", text)
    g = interpret(t)
    assert g.unclear and not propose(t, g)


def test_matching_recollection_without_evidence_is_unknown() -> None:
    t = task("shopping", "查我的鞋码，我记得是41码。系统不一致先问我。")
    t.observations = []
    g = interpret(t)
    from dbe.task_trigger import decide

    assert decide(t, g, g)["action"] == "clarify"
