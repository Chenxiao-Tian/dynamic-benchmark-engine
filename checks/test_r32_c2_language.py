"""Developer controls for role scope, ambiguous requests and oral queries."""

from typing import cast

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_types import Demo, Paper, Task
from dbe.paper_review import review
from dbe.r3_contract import Goal
from dbe.requirement_review import inspect_goal


def parse(scene: SceneName, text: str) -> tuple[Task, Goal]:
    t = fixture(Demo(scene=scene, brief=text, variant="base")).task
    return t, inspect_goal(t)


@pytest.mark.parametrize(
    "suffix",
    [
        "别往外传",
        "不准分享",
        "是隐私，不用展示",
        "，不要外发",
        "保密，严禁写出",
        "请勿向外发送",
        "保密，这项不许附上",
        "请别发给别人",
    ],
)
def test_postposed_vetoes(suffix: str) -> None:
    # Perturb the same scope marker across all registered field names.
    for scene, profile in PROFILES.items():
        for key, label in profile.labels.items():
            other = next(k for k in profile.labels if k != key)
            text = f"核对{profile.labels[other]}，{label}{suffix}"
            _, g = parse(cast(SceneName, scene), text)
            assert g.required == [other] and g.forbidden == [key] and not g.unclear, (
                text,
                g,
            )


@pytest.mark.parametrize(
    ("scene", "brief", "required", "bonus"),
    [
        ("ride", "我在哪儿等车，最后在哪儿下车？", ["pickup", "destination"], []),
        ("ride", "问下最后送到哪、在何处见面", ["pickup", "destination"], []),
        ("ride", "确认抵达时间，最好能带上车费", ["arrive"], ["budget"]),
        ("ride", "到达时间，顺手带上车种", ["arrive"], ["car"]),
        ("ride", "先查目的站，再顺手对一下车型", ["destination"], ["car"]),
        ("fitness", "谁一起练，训练多久？", ["minutes", "partner"], []),
        ("fitness", "告诉我人数就好，器材随意", ["partner"], ["equipment"]),
        ("fitness", "查训练地点，别发出声音", ["place", "noise"], []),
        ("fitness", "之前训练时间未定，今天器材一定要查", ["equipment"], []),
        ("breakfast", "这顿能花多少？用什么奶？", ["milk", "budget"], []),
        ("shopping", "请对一下楦头的宽窄。顺带查下鞋码。", ["width"], ["size"]),
        ("shopping", "鞋楦是窄是宽？退货条件是什么？", ["returns", "width"], []),
        ("meeting", "谁主持？这回聊些什么？", ["topic", "organizer"], []),
        (
            "meeting",
            "会上想讲点什么，几点开？顺手查下会议室。",
            ["start", "topic"],
            ["room"],
        ),
    ],
)
def test_ordinary_questions(
    scene: SceneName, brief: str, required: list[str], bonus: list[str]
) -> None:
    t, g = parse(scene, brief)
    assert not g.unclear and g.required == required and g.optional == bonus, g
    p = review(t, g, [Paper(id="ok", fields=required, bonus=bonus)])
    assert p["status"] == "waiting", p
    if len(required) > 1:
        short = review(t, g, [Paper(id="short", fields=required[1:])])
        assert not short["reference"] and short["status"] == "abstain"


@pytest.mark.parametrize(
    ("scene", "brief"),
    [
        ("ride", "核对上车点，位置我还没决定"),
        ("ride", "先看看车型和行李。上车点待定。"),
        ("ride", "查预算和车型，不要外发"),
        ("meeting", "主题和开会地点，别发出去"),
        ("meeting", "核对议题，参会方式尚未决定"),
        ("fitness", "训练地点未定，先查器材"),
        ("fitness", "查器材，练多久还没想好"),
        ("breakfast", "请确认交接方式，今天先不要给结果"),
        ("shopping", "品牌我还拿不准，核实预算和品类"),
        ("shopping", "查宽度不过暂缓推荐"),
    ],
)
def test_pending_or_ambiguous_scope_rejects_a_complete_paper(
    scene: SceneName, brief: str
) -> None:
    t, g = parse(scene, brief)
    assert g.unclear
    p = review(t, g, [Paper(id="full", fields=g.required)])
    assert p["status"] == "clarify" and p["reference"] == {} and not p["selected"]
