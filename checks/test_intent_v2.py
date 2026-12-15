"""Independent language boundaries for the second, scoped grammar."""

from copy import deepcopy

import pytest

from dbe.intent import FITNESS_ALIASES
from dbe.intent_v2 import check_constraints, extract_minutes, parse_intent


def test_business_catalog_does_not_acquire_training_aliases():
    aliases = {"place": ["配送位置"], "equipment": ["包装"], "delivery": ["送达时间"]}
    original = deepcopy(aliases)
    result = parse_intent(
        "昨天在家练了哑铃。今天必须核实送达时间，包装不限定。", aliases
    )
    assert result["required"] == ["delivery"]
    assert result["optional"] == ["equipment"]
    assert aliases == original


def test_followup_softens_only_its_antecedent():
    result = parse_intent(
        "必须核对到达时间。想订靠窗座位，没了也没关系。不要共享我的姓名。",
        {"name": ["姓名"], "arrival": ["到达时间"], "seat": ["座位"]},
    )
    assert result["required"] == ["arrival"]
    assert result["optional"] == ["seat"]
    assert result["forbidden"] == ["name"]


def test_priority_markers_must_not_split_a_word():
    result = parse_intent(
        "每次要核实地址，主要是价格得准确。颜色我更喜欢深的。",
        {"price": ["价格"], "address": ["地址"], "color": ["颜色"]},
    )
    assert result["required"] == ["price", "address"]
    assert result["optional"] == ["color"]


def test_no_retroactive_hard_to_soft_downgrade():
    result = parse_intent("必须单人。能少些声响更好。", FITNESS_ALIASES)
    assert result["required"] == ["partner"]
    assert result["optional"] == ["noise"]


def test_scope_of_earlier_mention_and_new_limit():
    result = parse_intent(
        "刚才提的四十五分钟作废。不能长于半小时，别打扰楼下。器材并非硬性要求。",
        FITNESS_ALIASES,
    )
    assert result["required"] == ["minutes", "noise"]
    assert result["optional"] == ["equipment"]
    assert not result["unclear"]


@pytest.mark.parametrize(
    "text", ["不超过十五分钟", "半小时以内", "最多10分钟", "十分钟后必须停止"]
)
def test_duration_ceiling_never_becomes_an_assertion(text):
    assert extract_minutes(text) is None
    assert parse_intent(text, FITNESS_ALIASES)["required"] == ["minutes"]
    assert check_constraints(text, {"minutes": "60"}).keys() == {"minutes"}
    assert not check_constraints(text, {"minutes": "10"})


@pytest.mark.parametrize(
    "text,field",
    [
        ("最多十五分钟，但至少还得练半小时", "minutes"),
        ("必须在家练，地点也必须是公园", "place"),
        ("只有徒手动作，必须用器械哑铃", "equipment"),
        ("务必使用弹力带，但不允许用弹力带", "equipment"),
    ],
)
def test_request_contradictions_require_clarification(text, field):
    assert field in parse_intent(text, FITNESS_ALIASES)["unclear"]
    assert field in check_constraints(text, {})


def test_mismatched_snapshot_and_proposal():
    facts = {"minutes": "20", "equipment": "弹力带", "place": "家"}
    copy = deepcopy(facts)
    why = check_constraints("今天只有一刻钟，去健身房用哑铃。", facts)
    assert why.keys() == {"minutes", "equipment", "place"}
    assert facts == copy
    assert not check_constraints(
        "上回健身房的哑铃不用管。本次在家，最好有瑜伽垫。", facts
    )
    assert not check_constraints("不用哑铃。在家就用弹力带。", facts)


def test_ignore_historical_and_optional_limits():
    facts = {"minutes": "20", "equipment": "哑铃", "place": "公园"}
    assert not check_constraints(
        "以前在家，昨天用弹力带。能把时长压到十五分钟就更好。", facts
    )
    assert not check_constraints("朋友说她只有十分钟。", facts)
    assert not check_constraints("每组做三分钟。", facts)


def test_disclosure_veto_survives_a_soft_request():
    result = parse_intent("不要分享之前的地址。能有地址挺好。", {"dropoff": ["地址"]})
    assert result["forbidden"] == ["dropoff"]
    assert result["unclear"] == ["dropoff"]
    assert result["required"] == result["optional"] == []


def test_revised_location_not_conflict_with_history():
    assert not check_constraints("地点从公园改成健身房。", {"place": "健身房"})
    assert check_constraints("场地必须改为公园。", {"place": "家"}).keys() == {"place"}


def test_snapshot_will_not_be_guessed_from_two_durations():
    assert "minutes" in check_constraints("总共15分钟", {"minutes": "15分钟或20分钟"})


@pytest.mark.parametrize(
    "text", ["她还有20分钟", "公交车还有20分钟到", "我只有20分钟车程", "每组锻炼20分钟"]
)
def test_nontraining_times_are_not_compared_to_total_window(text):
    assert not check_constraints(text, {"minutes": "15"})


def test_optional_field_must_not_downgrade_earlier_requirement():
    result = parse_intent("训练在家完成，没弹力带也行。", FITNESS_ALIASES)
    assert result["required"] == ["place"]
    assert result["optional"] == ["equipment"]
