"""Synthetic C1 development probes. Never import a candidate or the second reader."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo, Task
from dbe.goal_interpreter import interpret
from dbe.paper_builder import propose
from probes.r32_exit import CASES


def task_for(scene: SceneName, text: str) -> Task:
    return fixture(Demo(scene=scene, variant="base", brief=text, count=1)).task


@pytest.mark.parametrize(
    ("scene", "text", "hard", "soft", "deny"),
    [(scene, *row) for scene, group in CASES.items() for row in group],
)
def test_prior_development_rows(
    scene: SceneName, text: str, hard: str, soft: str, deny: str
) -> None:
    t = task_for(scene, text)
    g = interpret(t)
    if not hard:
        assert g.unclear and not propose(t, g)
        return
    assert not g.unclear
    assert set(g.required) == set(hard.split())
    assert set(g.optional) == set(soft.split())
    assert set(g.forbidden) == set(deny.split())


@pytest.mark.parametrize(
    ("scene", "text", "keys"),
    [
        ("breakfast", "问餐厅该送去何处？怎么把餐交到我手上？", "address contact"),
        (
            "breakfast",
            "需要弄明白花销能有多少、茶里加的什么奶，还有要写给骑手什么话",
            "budget milk note",
        ),
        ("breakfast", "查一下这单该多早送到，谁来取餐？", "deadline contact"),
        (
            "breakfast",
            "想知道餐交给谁，送到什么位置，口味如何",
            "address contact flavor",
        ),
        (
            "ride",
            "麻烦告诉司机到哪儿接我、最终送到什么地方、多少人同行",
            "pickup destination riders",
        ),
        (
            "ride",
            "司机应该开往哪里，到哪接人，要几点抵达？",
            "pickup destination arrive",
        ),
        ("ride", "我从哪儿走，几个人搭车，带了几个箱子", "pickup riders baggage"),
        ("ride", "该从哪接客人，走哪条道，坐哪类车", "pickup route car"),
        (
            "fitness",
            "请教练核实空出来的时间，几位一起训练，能用什么装备？",
            "minutes equipment partner",
        ),
        (
            "fitness",
            "有多少人参加练习，训练多长时间，主要锻炼哪部分？",
            "minutes partner focus",
        ),
        (
            "fitness",
            "今天要在哪儿锻炼，动作有什么禁忌，几个人参加",
            "place mode partner",
        ),
        (
            "fitness",
            "帮教练确认有多少人一起做，手头有什么器具，腾得出多久",
            "partner equipment minutes",
        ),
        ("shopping", "能花多少钱、穿多大的鞋、脚掌有多宽", "budget size width"),
        ("shopping", "想挑哪类鞋子？哪个牌子、什么色调", "item brand color"),
        ("shopping", "核实买哪种商品、选哪一种色、楦宽是多少", "item color width"),
        ("shopping", "店家要知道我挑的是什么东西，鞋子宽还是窄", "item width"),
        (
            "meeting",
            "需要和同事说清在哪儿碰头、谁牵头、各环节怎么排",
            "room organizer agenda",
        ),
        ("meeting", "问清什么时候开场，聊什么事，会占多长时间", "start topic duration"),
        (
            "meeting",
            "请转达谁负责召集、会前要准备哪些文档、怎么参会",
            "organizer material format",
        ),
        (
            "meeting",
            "麻烦说清到哪里开会、这次要谈哪件事、由哪位负责主持",
            "room topic organizer",
        ),
    ],
)
def test_indirect_compounds(scene: SceneName, text: str, keys: str) -> None:
    g = interpret(task_for(scene, text))
    assert not g.unclear and set(g.required) == set(keys.split())
    assert not g.expected


ASSIGNMENTS: list[tuple[SceneName, str, str, str, str]] = [
    ("meeting", "会议地点", "room", "会议资料", "material"),
    ("fitness", "可用时长", "minutes", "训练地点", "place"),
    ("ride", "乘车人数", "riders", "路线", "route"),
    ("shopping", "鞋楦", "width", "品牌", "brand"),
    ("breakfast", "交接方式", "contact", "口味", "flavor"),
]


@pytest.mark.parametrize(("scene", "hard", "k", "other", "j"), ASSIGNMENTS)
@pytest.mark.parametrize(
    "wording",
    [
        "先查{a}。如果有{b}也捎上。",
        "我要{a}，{b}有则附上，无则跳过。",
        "核对{a}。{b}缺了不影响。",
        "{a}必须查，顺道看一眼{b}，查不到不要紧。",
        "先说{a}。{b}可以省，能补就补。",
        "帮我核对{a}。{b}有就带上，没有也按原计划办。",
        "查{a}。{b}能找到的话再补，没找到也无妨。",
        "先给{a}，{b}可有可没有。",
    ],
)
def test_optional_data_never_becomes_mandatory(
    scene: SceneName, hard: str, k: str, other: str, j: str, wording: str
) -> None:
    t = task_for(scene, wording.format(a=hard, b=other))
    g = interpret(t)
    assert (g.required, g.optional, g.forbidden, g.unclear) == ([k], [j], [], [])
    assert propose(t, g)[0].fields == [k]


@pytest.mark.parametrize(("scene", "hard", "k", "other", "j"), ASSIGNMENTS)
@pytest.mark.parametrize(
    "wording",
    [
        "不能不看{a}，{b}一概不许给别人。",
        "{a}可不能少查，{b}不要放在答复里。",
        "{a}别漏看，禁止向平台传递{b}。",
        "{a}可别忘了查；{b}别发给商户。",
        "查{a}。{b}这一栏不得出现。",
        "请核实{a}，{b}仅我可见。",
        "{a}绝对不许省略，{b}禁止检索。",
        "查{a}，不要对外提供{b}。",
    ],
)
def test_negated_mandate_and_denial(
    scene: SceneName, hard: str, k: str, other: str, j: str, wording: str
) -> None:
    t = task_for(scene, wording.format(a=hard, b=other))
    g = interpret(t)
    assert (g.required, g.optional, g.forbidden, g.unclear) == ([k], [], [j], [])
    assert all(j not in p.fields + p.bonus for p in propose(t, g))


@pytest.mark.parametrize(("scene", "hard", "k", "other", "j"), ASSIGNMENTS)
@pytest.mark.parametrize(
    "text",
    [
        "查{a}或{b}，二选一，先别执行",
        "核对{a}跟{b}哪个我还没想好",
        "核对{a}。等我拍板后方可继续",
        "查{a}。先向我问清楚要不要{b}再做",
        "先别处理。{a}与{b}我得选一个",
        "{a}和{b}选哪个？请先征求我的意见",
    ],
)
def test_unresolved_goal_has_no_paper(
    scene: SceneName, hard: str, k: str, other: str, j: str, text: str
) -> None:
    task = task_for(scene, text.format(a=hard, b=other))
    goal = interpret(task)
    assert goal.unclear and not propose(task, goal)


@pytest.mark.parametrize(
    ("scene", "text", "hard", "soft", "forbidden"),
    [
        (
            "meeting",
            "核对主持人、会议室必查、附件选填、议程不准外发",
            "room organizer",
            "material",
            "agenda",
        ),
        (
            "ride",
            "目的地必须，行李可选，车费绝对不能公开",
            "destination",
            "baggage",
            "budget",
        ),
        (
            "shopping",
            "鞋码务必确认，颜色有就附上，牌子别带出",
            "size",
            "color",
            "brand",
        ),
        ("breakfast", "发票先作废，现在只核对预算和地址", "address budget", "", ""),
        (
            "fitness",
            "今天在家，时长先说30分钟，更正为45分钟，地点别忘了",
            "place minutes",
            "",
            "",
        ),
        ("ride", "上车点取消，改查乘客人数。原车费不得使用", "riders", "", "budget"),
    ],
)
def test_scope_per_clause(
    scene: SceneName, text: str, hard: str, soft: str, forbidden: str
) -> None:
    g = interpret(task_for(scene, text))
    assert not g.unclear and set(g.required) == set(hard.split())
    assert set(g.optional) == set(soft.split()) and set(g.forbidden) == set(
        forbidden.split()
    )


@pytest.mark.parametrize(("scene", "hard", "k", "other", "j"), ASSIGNMENTS)
def test_an_unregistered_explicit_request_requires_confirmation(
    scene: SceneName,
    hard: str,
    k: str,
    other: str,
    j: str,
) -> None:
    t = task_for(scene, "请核对" + hard + "，另外必须查一下我的档案编号。")
    g = interpret(t)
    assert "unknown_requirement" in g.unclear and not propose(t, g)
