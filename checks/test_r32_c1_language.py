"""Field-local constraints and global deferrals. Synthetic variants only."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import SceneName
from dbe.context_types import Demo
from dbe.goal_interpreter import interpret
from dbe.paper_builder import propose


@pytest.mark.parametrize(
    ("scene", "explicit", "hard", "term", "key"),
    [
        ("fitness", "核对音量", "noise", "时长", "minutes"),
        ("meeting", "查议程", "agenda", "资料", "material"),
        ("shopping", "看看尺寸", "size", "颜色", "color"),
        ("breakfast", "再核对发票", "invoice", "备注", "note"),
        ("ride", "我想查车型", "car", "人数", "riders"),
    ],
)
@pytest.mark.parametrize(
    "form",
    [
        "{f}切勿转发",
        "请别往外说{f}",
        "{f}只供内部使用",
        "{f}是隐私，别写上去",
        "不要把{f}带出去",
        "请将{f}保密，不能附上",
    ],
)
def test_veto_position(
    scene: SceneName, explicit: str, hard: str, term: str, key: str, form: str
) -> None:
    task = fixture(
        Demo(scene=scene, variant="base", brief=explicit + "，" + form.format(f=term))
    ).task
    g = interpret(task)
    assert (g.required, g.forbidden, g.unclear) == ([hard], [key], [])
    assert all(key not in p.fields + p.bonus for p in propose(task, g))


@pytest.mark.parametrize(
    "hold",
    [
        "暂时别出结论",
        "还拿不准，等我确定",
        "等我核实完再发",
        "先不要给结果",
        "地点还没定好",
        "这两种选择我没想清楚",
        "要等我确认后再答复",
        "先不下结论",
        "暂缓给我答案",
        "我还没拿定主意",
    ],
)
def test_pause_is_binding_without_repeating_a_field(hold: str) -> None:
    task = fixture(
        Demo(scene="ride", variant="base", brief="麻烦核对出发地、车型。" + hold)
    ).task
    goal = interpret(task)
    assert goal.unclear and propose(task, goal) == []


@pytest.mark.parametrize(
    ("scene", "text", "required", "optional"),
    [
        ("ride", "司机去哪接我，在哪下车？", ["pickup", "destination"], []),
        ("ride", "查询路线偏好和人数", ["riders", "route"], []),
        ("ride", "先看行李，可以的话带上车型", ["baggage"], ["car"]),
        ("ride", "得知道终点，顺带附上车型", ["destination"], ["car"]),
        ("ride", "在哪儿等车，到什么地方下车", ["pickup", "destination"], []),
        ("meeting", "几点开场，大家要聊些什么？", ["start", "topic"], []),
        (
            "meeting",
            "看下几时开始、讨论啥、还有谁主持",
            ["start", "topic", "organizer"],
            [],
        ),
        ("breakfast", "早餐允许花多少钱，奶选的是哪一款", ["milk", "budget"], []),
        ("shopping", "楦头宽不宽，价位是多少", ["budget", "width"], []),
    ],
)
def test_multiple_checks(
    scene: SceneName, text: str, required: list[str], optional: list[str]
) -> None:
    task = fixture(Demo(scene=scene, variant="base", brief=text)).task
    goal = interpret(task)
    assert (goal.required, goal.optional, goal.unclear) == (required, optional, [])


def test_unknown_prohibition_has_no_automatic_target() -> None:
    task = fixture(
        Demo(scene="ride", variant="base", brief="核对车型。别外传我的学校名称")
    ).task
    assert "privacy" in interpret(task).unclear


@pytest.mark.parametrize(
    ("text", "hard", "soft"),
    [
        ("问一下车费和车型", ["budget", "car"], []),
        ("查下车型，核实到站时间", ["arrive", "car"], []),
        ("核实起点、目的地、顺便查一下车费", ["pickup", "destination"], ["budget"]),
        ("确认乘车人数，若方便也带上车型", ["riders"], ["car"]),
        ("在哪里接，送我到什么地方", ["pickup", "destination"], []),
        ("查一下车型和下车点", ["destination", "car"], []),
        ("确认路线偏好，有空再问一下车费", ["route"], ["budget"]),
    ],
)
def test_ride_noun_boundaries(text: str, hard: list[str], soft: list[str]) -> None:
    goal = interpret(fixture(Demo(scene="ride", variant="base", brief=text)).task)
    assert (goal.required, goal.optional, goal.unclear) == (hard, soft, [])


@pytest.mark.parametrize(
    "veto",
    [
        "位置禁止告诉他人",
        "训练地点别给其他人看",
        "地点不能让别人知道",
        "地点不要写在回复里",
        "训练地点只限我看",
        "位置我不许公布",
        "地点不准说",
        "位置别提",
    ],
)
def test_named_recipient_veto(veto: str) -> None:
    goal = interpret(
        fixture(Demo(variant="base", brief="我需要器材信息。" + veto)).task
    )
    assert goal.required == ["equipment"]
    assert goal.forbidden == ["place"] and not goal.unclear


@pytest.mark.parametrize("text", ["最好不要发出声音", "别发出响动", "不许有噪音"])
def test_noiseless_request_is_not_a_veto_on_noiselessness(text: str) -> None:
    goal = interpret(fixture(Demo(variant="base", brief="今天在家练。" + text)).task)
    assert "noise" in goal.required + goal.optional and not goal.forbidden


@pytest.mark.parametrize(
    "question",
    [
        "查一下车型、目的地和到站时间",
        "核对下车点和到站时间",
        "查询车费、到站时刻和目的地",
    ],
)
def test_station_time_is_not_the_station_name(question: str) -> None:
    g = interpret(fixture(Demo(scene="ride", variant="base", brief=question)).task)
    assert {"destination", "arrive"} <= set(g.required)
    assert not g.unclear and not g.expected


@pytest.mark.parametrize(
    "veto",
    ["价钱不写", "请勿列出车费", "请不要在报告里提及价格", "不要在内容中写入我的车费"],
)
def test_negation_survives_named_output_surface(veto: str) -> None:
    g = interpret(
        fixture(Demo(scene="ride", variant="base", brief="请核对行李，" + veto)).task
    )
    assert (g.required, g.forbidden, g.unclear) == (["baggage"], ["budget"], [])
