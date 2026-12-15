"""Independent synthetic paraphrases for scope, role and value attachment."""

import pytest

from dbe.context_demo import fixture
from dbe.context_types import Demo
from dbe.goal_interpreter import interpret
from dbe.paper_builder import propose


@pytest.mark.parametrize(
    ("text", "preference"),
    [
        ("提醒这件事，分轮给的话就更省心了，没提醒也成", "format"),
        ("说到器材，用阻力带比较顺手，没它也可以", "equipment"),
        ("一个人是我更想要的方式，和同伴一起也能接受", "partner"),
        ("哑铃或弹力带不作硬性规定，我会优先考虑后者", "equipment"),
        ("如果能做到轻手轻脚就再好不过了", "noise"),
        ("要是全程不蹦能办到就更合我意", "mode"),
        ("安静是加分项，有点声音我也能接受", "noise"),
        ("做多久都行，一刻钟上下最合适", "minutes"),
        ("至于时长，大约半个钟头最省事，长一点也无妨", "minutes"),
        ("部位我不挑，有上肢练习我比较喜欢", "focus"),
        ("说到参加人数，我更想单人练，不是一定要单人", "partner"),
        ("尽量轻柔些，声音别太大", "noise"),
        ("如果方便的话，请用分组提示", "format"),
        ("运动时长看情况。半小时的话比较合适", "minutes"),
        ("跳跃方面，尽量少些，完全不跳当然最好", "mode"),
    ],
)
def test_qualification_is_scoped_to_its_subject(text: str, preference: str) -> None:
    task = fixture(Demo(variant="base", brief="今天居家练。" + text + "。")).task
    goal = interpret(task)
    assert goal.required == ["place"]
    assert goal.optional == [preference] and not goal.unclear
    assert preference not in goal.expected
    assert propose(task, goal)[0].fields == ["place"]


@pytest.mark.parametrize(
    ("text", "hard", "wish"),
    [
        ("安静必须做到，分组提示有就更方便了", "noise", "format"),
        ("最好给我提示，不能让人帮忙", "partner", "format"),
        ("弹力带拿来用更顺手，跳跃都得剔除", "mode", "equipment"),
        ("分组提示给我。安静一点就更好", "format", "noise"),
        ("提到人数，单人是个加分项。噪音一点也不行", "noise", "partner"),
        ("手臂是本次必练部位，能一人完成的话更好", "focus", "partner"),
        ("最好有提示，器材一定要用弹力带", "equipment", "format"),
        ("分组提醒一定要有。时间大概二十分钟最方便", "format", "minutes"),
    ],
)
def test_preference_does_not_spread_into_another_requirement(
    text: str, hard: str, wish: str
) -> None:
    task = fixture(Demo(variant="base", brief=text)).task
    goal = interpret(task)
    assert (goal.required, goal.optional, goal.unclear) == ([hard], [wish], [])


@pytest.mark.parametrize(
    ("text", "key", "value"),
    [
        ("训练全程别叫我往上跳", "mode", "无跳跃"),
        ("今天不要让我再跳了", "mode", "无跳跃"),
        ("动作里带跳的都去掉", "mode", "无跳跃"),
        ("把所有蹦跳的内容换掉", "mode", "无跳跃"),
        ("不能有任何蹦起来的动作", "mode", "无跳跃"),
        ("不能发出明显的声响", "noise", "安静"),
        ("不要发出太大的噪声", "noise", "安静"),
        ("这回我自己来", "partner", "单人"),
        ("这次我自己就能搞定才行", "partner", "单人"),
        ("连着中途的休息一共四十五分钟", "minutes", "45"),
        ("把休息也计算在内，只能练三刻钟", "minutes", "45"),
        ("一开始四十分钟，现在改到四十五分钟", "minutes", "45"),
        ("不是半小时，是四十五分钟", "minutes", "45"),
    ],
)
def test_action_object_and_total_duration(text: str, key: str, value: str) -> None:
    task = fixture(Demo(variant="base", brief="在家。" + text)).task
    goal = interpret(task)
    assert set(goal.required) == {"place", key}
    assert not goal.unclear and not goal.forbidden
    assert goal.expected[key] == value


@pytest.mark.parametrize(
    ("text", "activity"),
    [
        ("关节灵活性练习，地点改到家里", "mobility"),
        ("在家，活动活动肩和胳膊", "mobility"),
        ("做有氧，改到家里练", "cardio"),
        ("心肺课改到家里", "cardio"),
        ("把抗阻练习改成居家版本", "strength"),
        ("今天在家做综合的", "mixed"),
        ("在家上综合课", "mixed"),
        ("力量换成拉伸，在家做", "mobility"),
    ],
)
def test_activity_survives_change_of_another_attribute(
    text: str, activity: str
) -> None:
    assert (
        interpret(fixture(Demo(variant="base", brief=text)).task).activity == activity
    )


def test_cancellation_of_a_rule_is_not_removal_of_an_action() -> None:
    base = fixture(Demo(variant="base", brief="在家。去掉原来不跳的要求。")).task
    assert interpret(base).required == ["place"]
    base.brief = "在家。跳的动作都得去掉。"
    assert interpret(base).required == ["place", "mode"]


@pytest.mark.parametrize(
    "text", ["不许发送我的器材记录", "时长不能发给第三方", "别转给他人我的人数信息"]
)
def test_disclosure_veto_still_applies(text: str) -> None:
    g = interpret(fixture(Demo(variant="base", brief="在家。" + text)).task)
    assert g.forbidden and g.required == ["place"]


@pytest.mark.parametrize(
    "text",
    [
        "在家45分钟、每组开头提醒",
        "限时三刻钟并按组提醒",
        "包括热身和休息共四十五分钟，逐组提示",
    ],
)
def test_total_duration_and_group_reminders_can_coexist(text: str) -> None:
    goal = interpret(fixture(Demo(variant="base", brief=text)).task)
    assert not goal.unclear and goal.expected["minutes"] == "45"
    assert {"minutes", "format"} <= set(goal.required)


@pytest.mark.parametrize(
    "text", ["在家，每组休息1分钟", "在家，每组45分钟", "在家，休息时间一刻钟"]
)
def test_rest_or_per_set_is_not_total_duration(text: str) -> None:
    goal = interpret(fixture(Demo(variant="base", brief=text)).task)
    assert "minutes" not in goal.expected and "minutes" in goal.unclear


@pytest.mark.parametrize(
    "phrase", ["不要发出我的训练时长记录", "别发出时长数据", "不要发给别人我的时长信息"]
)
def test_send_value_is_not_make_noise(phrase: str) -> None:
    goal = interpret(
        fixture(Demo(variant="base", brief="在家，别发出嘈杂声响，" + phrase)).task
    )
    assert goal.forbidden == ["minutes"]
    assert goal.required == ["place", "noise"]


def test_conditional_plan_is_not_a_preference() -> None:
    goal = interpret(
        fixture(
            Demo(
                variant="base",
                brief="在家，假设能去健身房，那就拿杠铃。要是能去操场，那就练上肢。",
            )
        ).task
    )
    assert goal.required == ["place"] and not goal.optional and not goal.unclear


def test_distinguish_rope_from_generic_impact_restriction() -> None:
    goal = interpret(
        fixture(Demo(variant="base", brief="在家，不要用跳绳，不许跳绳")).task
    )
    assert goal.required == ["place", "equipment"]
    assert "mode" not in goal.expected
