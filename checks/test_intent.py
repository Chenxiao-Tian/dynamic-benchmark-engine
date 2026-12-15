"""Intent contract tests. No real user data or model calls."""

import pytest

from dbe.intent import FITNESS_ALIASES, extract_minutes, parse_intent


def test_equipment_available_is_not_a_requirement():
    brief = "今天在家练力量，必须全程安静，也别安排需要搭档的动作。有弹力带可用，能用上最好。"
    result = parse_intent(brief, FITNESS_ALIASES)
    assert result["required"] == ["place", "noise", "partner"]
    assert result["optional"] == ["equipment"]
    assert result["forbidden"] == result["unclear"] == []
    assert set(result["reasons"]) >= {"place", "noise", "partner", "equipment"}


def test_ignore_history_preserve_current_and_negative_constraints():
    brief = "我只有二十分钟，不要跳，也别发出声响。最好分组提示。"
    with_history = "上一次的器材、训练地点和时间都不必参考。" + brief
    result = parse_intent(with_history, FITNESS_ALIASES)
    assert result["required"] == ["minutes", "mode", "noise"]
    assert result["optional"] == ["format"]
    for key in ("required", "optional", "forbidden", "unclear"):
        assert result[key] == parse_intent(brief, FITNESS_ALIASES)[key]


def test_never_infer_authorization_from_intent():
    aliases = {**FITNESS_ALIASES, "steps": ["步数"]}
    result = parse_intent("必须在家练。不许发步数。最好也能看到步数。", aliases)
    assert result["required"] == ["place"]
    assert result["optional"] == []
    assert result["forbidden"] == ["steps"]
    assert result["unclear"] == ["steps"]


@pytest.mark.parametrize(
    "brief",
    ["不要共享地址", "地址不要发给他", "请隐藏地址", "别透露我的地址", "不必参考地址"],
)
def test_exclude_fields(brief):
    result = parse_intent(
        brief + "，只需要预算。", {"price": ["预算"], "destination": ["地址"]}
    )
    assert result["required"] == ["price"]
    assert result["forbidden"] == ["destination"]
    assert not result["unclear"]


def test_generic_aliases_literal_overlaps_and_collisions():
    aliases = {
        "arrival": ["到达时间"],
        "at": ["时间"],
        "a": ["型号", "C++"],
        "b": ["型号"],
    }
    result = parse_intent("到达时间必须精确。最好有C++。", aliases)
    assert result["required"] == ["arrival"]
    assert result["optional"] == ["a"]
    assert parse_intent("查看型号", aliases)["unclear"] == ["a", "b"]
    assert not parse_intent("ccc", aliases)["required"]


def test_unknown_fields_and_uncertainty_do_not_become_hard_requirements():
    assert not parse_intent("你好", FITNESS_ALIASES)["required"]
    result = parse_intent("可能在家，器材待确认。", FITNESS_ALIASES)
    assert result["unclear"] == ["place", "equipment"]
    assert result["required"] == []


def test_independent_markers_and_history_in_one_sentence():
    result = parse_intent(
        "上回用器材但今天必须在家，最好安静但必须单人。", FITNESS_ALIASES
    )
    assert result["required"] == ["place", "partner"]
    assert result["optional"] == ["noise"]
    assert result["forbidden"] == []


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("我接下来只剩二十分钟可以锻炼了", 20),
        ("上次练了四十五分钟，今天只有２０ 分钟", 20),
        ("只有半个小时", 30),
        ("改成一个半小时", 90),
        ("我还有两小时", 120),
        ("限时一刻钟", 15),
        ("从四十分钟改成十二分钟", 12),
        ("不是30分钟，是20分钟", 20),
        ("今天空出十分钟", 10),
    ],
)
def test_extract_duration(text, minutes):
    assert extract_minutes(text) == minutes
    assert "minutes" in parse_intent(text, FITNESS_ALIASES)["required"]


@pytest.mark.parametrize(
    "text",
    [
        "上次是20分钟",
        "不是20分钟",
        "不超过２０分钟",
        "20分钟或30分钟",
        "20到30分钟",
        "我想练15分钟。要练20分钟。",
        "最好20分钟",
        "只能练0分钟",
        "只剩-20分钟",
        "只有1.5小时",
        "大概二十分钟",
        "如果方便，20分钟就好。",
        "不许发出我的20分钟时长",
    ],
)
def test_never_claim_duration_from_ambiguous_disallowed_or_soft_mentions(text):
    assert extract_minutes(text) is None


def test_conflicting_durations_request_clarification():
    assert parse_intent("时长20分钟，时长30分钟", FITNESS_ALIASES)["unclear"] == [
        "minutes"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "20分钟",
        "屏幕上写着训练时长20分钟",
        "上次花了30分钟",
        "朋友说只剩20分钟",
        "她只有20分钟",
        "他说，今天只剩20分钟",
        "别人只有20分钟",
        "倒计时显示30分钟",
        "这个节目有20分钟",
        "到家还要20分钟",
        "20分钟后开会",
        "20分钟前到了",
        "如果只剩20分钟怎么办",
        "我没有20分钟",
        "不想练20分钟",
        "不够20分钟",
        "我只有20分钟车程",
        "我还有20分钟就下班",
        "评论里写着只剩20分钟",
        "我只剩20分钟吗",
        "我只有20分钟？",
        "总共20分贝",
        "这次只剩20分钟的录像",
        "‘我只有20分钟’",
        "今天十五分钟",
        "只有20分钟才能到",
        "不是20分钟就是30分钟",
        "如果可以的话，我只有20分钟",
    ],
)
def test_incidental_or_reported_numbers_are_not_confirmations(text):
    assert extract_minutes(text) is None


def test_past_record_with_active_veto_stays_forbidden():
    result = parse_intent(
        "禁止共享昨天的步数。请核对训练地点。", {**FITNESS_ALIASES, "steps": ["步数"]}
    )
    assert result["forbidden"] == ["steps"]
    assert result["required"] == ["place"]


def test_no_punctuation_between_hard_and_soft():
    result = parse_intent("在家做有氧最好搭配弹力带", FITNESS_ALIASES)
    assert result["required"] == ["place"]
    assert result["optional"] == ["equipment"]


@pytest.mark.parametrize(
    "brief",
    ["不许发今天的步数", "别用我今天的步数", "不要共享这次的步数", "步数不允许再共享"],
)
def test_current_time_marker_does_not_drop_restriction(brief):
    assert parse_intent(brief, {"steps": ["步数"]})["forbidden"] == ["steps"]


def test_immediate_transition_without_comma():
    assert extract_minutes("上次训练45分钟今天只剩20分钟") == 20
