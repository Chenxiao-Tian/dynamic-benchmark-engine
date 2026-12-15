"""Crossed minimal pairs for the C2 bounded language. No evaluation data."""

import pytest

from dbe.context_demo import fixture
from dbe.context_types import Demo, Paper, Task
from dbe.paper_review import review
from dbe.requirement_review import inspect_goal


def _task(brief: str) -> Task:
    return fixture(Demo(brief=brief, variant="update")).task


@pytest.mark.parametrize(
    ("instruction", "key", "value"),
    [
        ("活动肩和胳膊", "focus", "上肢"),
        ("练肩臂", "focus", "上肢"),
        ("活动肩背", "focus", "上肢"),
        ("把跳跃动作换掉", "mode", "无跳跃"),
        ("剔除腾空动作", "mode", "无跳跃"),
        ("取消所有蹦跳动作", "mode", "无跳跃"),
        ("控制好声响", "noise", "安静"),
        ("保持小音量", "noise", "安静"),
        ("避免影响邻居休息", "noise", "安静"),
        ("独自来做", "partner", "单人"),
        ("自己搞定", "partner", "单人"),
        ("每一组都给个口令", "format", "分组提示"),
        ("逐组告诉我怎么做", "format", "分组提示"),
        ("一组组带着练", "format", "分组提示"),
    ],
)
@pytest.mark.parametrize("prefer", [False, True])
def test_role_permutation(instruction: str, key: str, value: str, prefer: bool) -> None:
    marker = "如果可以就" if prefer else "必须"
    t = _task(f"地点在家。{marker}{instruction}。")
    audit = inspect_goal(t)
    assert audit.required == (["place"] if prefer else ["place", key])
    assert audit.optional == ([key] if prefer else [])
    assert not audit.unclear
    if not prefer:
        assert audit.expected[key] == value
    short = Paper(id="short", fields=["place"])
    hard = Paper(id="hard", fields=["place", key])
    soft = Paper(id="soft", fields=["place"], bonus=[key])
    p = review(t, audit, [hard, short, soft])
    assert p["status"] == "waiting" and p["paper_id"] == ("soft" if prefer else "hard")


@pytest.mark.parametrize(
    ("body", "soft"),
    [
        ("单人是个加分项，有人陪练也接受", "partner"),
        ("声响越低越好", "noise"),
        ("部位随便，偏向活动肩关节", "focus"),
        ("有器材当然方便，可用可不用", "equipment"),
        ("每一组都能提醒我就更省心了", "format"),
        ("能做个二十分钟左右最合适", "minutes"),
        ("要是能完全不蹦，那就更好了", "mode"),
        ("要能不跳，我会比较喜欢", "mode"),
        ("提示一组一组来就更方便", "format"),
        ("至于跳跃，能避免最好", "mode"),
        ("器械不重要，可用弹力带就加分", "equipment"),
        ("时间不太在意，二十分钟很理想", "minutes"),
    ],
)
def test_soft_modifiers(body: str, soft: str) -> None:
    a = inspect_goal(_task("请在家完成，" + body))
    assert (a.required, a.optional, a.unclear) == (["place"], [soft], [])


@pytest.mark.parametrize(
    ("brief", "activity", "must"),
    [
        ("之前想练腿，今天在家活动肩膀", "mobility", ["place", "focus"]),
        ("不练下半身了，在家练肩部力量", "strength", ["place", "focus"]),
        ("先练力量。改成有氧，地点在家", "cardio", ["place"]),
        ("灵活性运动改到家里做", "mobility", ["place"]),
        ("有氧换成居家版，用弹力带", "cardio", ["place", "equipment"]),
        ("在家练综合课程，没搭子，别弄出声", "mixed", ["place", "noise", "partner"]),
        ("要做混合训练，每一组开始都告诉我动作", "mixed", ["format"]),
        ("在家，四十五分钟。说错了，应该是二十分钟。", "neutral", ["minutes", "place"]),
        ("在家把总时长从半小时调成二十分钟", "neutral", ["minutes", "place"]),
        (
            "在家练肩。还要避免打扰楼下，分组带练。",
            "neutral",
            ["place", "noise", "focus", "format"],
        ),
        ("居家练，我来自己完成，不让他人帮忙", "neutral", ["place", "partner"]),
        ("原先练双人。如今我自己来，别发出声响", "neutral", ["noise", "partner"]),
    ],
)
def test_revisions_and_scope(brief: str, activity: str, must: list[str]) -> None:
    a = inspect_goal(_task(brief))
    assert (a.activity, a.required, a.optional, a.unclear) == (activity, must, [], [])


@pytest.mark.parametrize(
    "brief",
    [
        "不要练肩臂",
        "训练只针对腿部",
        "卧推一定要别人帮忙",
        "必须有人配合",
        "必须两个人练",
        "必须大声播放音乐",
        "不许保持安静",
        "不准去掉跳跃",
        "务必要跳起来",
        "希望跳但必须不跳也必须跳",
        "不能不跳",
        "不能不找搭档",
        "禁止读地点，又要查地点",
        "这次练二十分钟，四十五分钟",
        "必须在家，必须在户外",
        "只练肱二头肌，禁止动肩",
        "必须深蹲",
    ],
)
def test_negative_controls(brief: str) -> None:
    t = _task("请在家训练。" + brief)
    a = inspect_goal(t)
    assert a.unclear, a
    p = review(t, a, [Paper(id="attempt", fields=a.required or ["place"])])
    assert p["status"] == "clarify" and not p["reference"]


def test_safety_over_soft_follow_up() -> None:
    a = inspect_goal(_task("在家，必须不跳。不强求分组提示。"))
    assert a.required == ["place", "mode"] and a.optional == ["format"]
    b = inspect_goal(_task("在家练。别问器材。更正为弹力带。"))
    assert b.unclear and "equipment" in b.forbidden


@pytest.mark.parametrize(
    ("text", "must", "soft"),
    [
        ("尽量轻一点，别太吵", ["place"], ["noise"]),
        ("尽量轻一点，但绝不能吵到人", ["place", "noise"], []),
        ("时长随我，20分钟比较合适", ["place"], ["minutes"]),
        ("时间随我，20分钟比较合适", ["place"], ["minutes"]),
        ("今天二十分钟以内，每组提醒一次", ["minutes", "place", "format"], []),
        ("不是四十五分钟，是二十分钟", ["minutes", "place"], []),
        ("四十五分钟。口误，二十分钟", ["minutes", "place"], []),
        ("取消跳跃动作", ["place", "mode"], []),
        ("取消不跳限制", ["place"], []),
        ("取消不跳限制，但我现在又不想跳", ["place", "mode"], []),
    ],
)
def test_adjacent_modifiers(text: str, must: list[str], soft: list[str]) -> None:
    a = inspect_goal(_task("在家，" + text))
    assert (a.required, a.optional, a.unclear) == (must, soft, [])


@pytest.mark.parametrize(
    "text",
    [
        "整节课只提示一次",
        "不要逐组提醒",
        "我一定要独练又要有人配合",
        "每分钟必须跳，不能吵到人",
        "要跳但不要发出声音",
        "四十五分钟，是二十分钟",
        "必须大声喊口号",
        "只能双人完成，不能跳",
        "一直要器械但不许收集器械信息",
        "必须哑铃辅助，最好有弹力带",
        "今天练肩，主练大腿",
    ],
)
def test_conflicting_values(text: str) -> None:
    t = _task("居家，" + text)
    a = inspect_goal(t)
    assert a.unclear
