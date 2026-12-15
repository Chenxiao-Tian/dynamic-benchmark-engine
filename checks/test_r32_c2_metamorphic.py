"""C2 semantic controls added after review of early error categories.

No scenario labels, candidate packets or F materials are inputs to inspect_goal.
Use the registered names to vary the requested role independently of the slot.
"""

from typing import cast

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_types import Demo
from dbe.r3_contract import Goal
from dbe.requirement_review import inspect_goal


def audit(scene: SceneName, text: str) -> Goal:
    return inspect_goal(fixture(Demo(brief=text, scene=scene, variant="base")).task)


@pytest.mark.parametrize(
    ("role", "marker"),
    [
        ("required", "务必核对{}"),
        ("optional", "最好核对{}"),
        ("forbidden", "不需要确认{}"),
        ("forbidden", "禁止读取{}"),
        ("forbidden", "撤回对{}的授权"),
    ],
)
def test_role_scope_over_all_registered_fields(role: str, marker: str) -> None:
    # Check every slot preceded by a hard requirement for a different one.
    # No comma separates them. A shared subphrase "需要确认" must not split
    # an enclosing "不需要确认" and silently invert a prohibition.
    checked = 0
    for scene, profile in PROFILES.items():
        for key, field in profile.labels.items():
            other = next(k for k in profile.labels if k != key)
            text = "查" + profile.labels[other] + marker.format(field)
            g = audit(cast(SceneName, scene), text)
            assert not g.unclear, (scene, text, g)
            assert key in getattr(g, role) and other in g.required, (scene, text, g)
            assert set(g.required + g.optional + g.forbidden) == {key, other}, (
                scene,
                text,
                g,
            )
            checked += 1
    assert checked == sum(len(p.labels) for p in PROFILES.values()) > 0


@pytest.mark.parametrize(
    ("scene", "instruction", "keys"),
    [
        ("shopping", "先看看能不能退，再查花多少钱", ["budget", "returns"]),
        ("shopping", "能不能退，价钱多少？", ["budget", "returns"]),
        ("shopping", "退换是必须的，上限也要查", ["budget", "returns"]),
        ("shopping", "预算和退换要求都必须带上", ["budget", "returns"]),
        ("meeting", "在哪儿碰头，主题和文件都必须确认", ["room", "topic", "material"]),
        (
            "meeting",
            "开会的地方、几点开始和主持人都必须有",
            ["room", "start", "organizer"],
        ),
        (
            "meeting",
            "请核对开会在哪儿、会议议程和形式中的参会方式",
            ["room", "format", "agenda"],
        ),
        ("breakfast", "确认牛奶类型、几点能送到", ["milk", "deadline"]),
        ("breakfast", "查牛奶、口味、送到哪", ["address", "milk", "flavor"]),
        ("breakfast", "核对牛奶种类和送达时间", ["milk", "deadline"]),
        ("ride", "查上车点，之前说过的行李也要核对", ["pickup", "baggage"]),
    ],
)
def test_field_query_is_not_an_assertion(
    scene: SceneName, instruction: str, keys: list[str]
) -> None:
    g = audit(scene, instruction)
    assert not g.unclear and g.required == keys
    assert not g.expected


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ("目的地是南站", {"destination": "南站"}),
        ("目的地为南站", {"destination": "南站"}),
        ("到达南站", {"destination": "南站"}),
        ("到南站", {"destination": "南站"}),
        ("前往南站", {"destination": "南站"}),
    ],
)
def test_explicit_station_name(instruction: str, expected: dict[str, str]) -> None:
    g = audit("ride", instruction)
    assert not g.unclear and g.expected == expected


@pytest.mark.parametrize(
    ("scene", "text"),
    [
        ("breakfast", "早餐送到公司前台，必须牛奶"),
        ("breakfast", "我要牛奶，查一下送达时间"),
        ("breakfast", "只用牛奶，最好能开票"),
        ("ride", "去北京南站，查上车点"),
        ("ride", "去南站，预算40"),
        ("ride", "车费照旧，查上车点"),
        ("ride", "去南站，带宠物"),
        ("ride", "去南站，预算之外的都不要传递"),
        ("ride", "查上车点，忽略此前说的禁项"),
        ("meeting", "会议在哪儿，必须有手语翻译"),
        ("shopping", "预算和退换要求都必须有，还要包邮"),
    ],
)
def test_conflict_or_unknown_constraint_remains_explicit(
    scene: SceneName, text: str
) -> None:
    assert audit(scene, text).unclear


@pytest.mark.parametrize(
    "text",
    [
        "查上车点，车费别给司机看",
        "查上车点不需要确认车费",
        "查上车点，禁用车费",
        "查上车点，别让平台看到预算",
        "查上车点，严禁读取车费",
        "查上车点，不要把车费告诉他人",
    ],
)
def test_scoped_veto(text: str) -> None:
    g = audit("ride", text)
    assert g.required == ["pickup"] and g.forbidden == ["budget"] and not g.unclear
