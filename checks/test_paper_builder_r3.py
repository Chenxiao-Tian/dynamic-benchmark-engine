"""C1 regression pairs use only the public, synthetic business fixtures."""

import pytest

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_types import Demo, Paper, Requirements, Task, Variant
from dbe.goal_interpreter import interpret
from dbe.paper_builder import describe, propose
from dbe.question_alignment import alignment_issue


def request(brief: str) -> Task:
    return fixture(Demo(variant="base", brief=brief, count=1)).task


@pytest.mark.parametrize(
    ("scene", "fields", "bonus", "switched", "other_bonus"),
    [
        (
            "breakfast",
            ["address", "milk", "deadline"],
            "note",
            ["budget", "contact", "flavor"],
            "invoice",
        ),
        (
            "ride",
            ["pickup", "destination", "arrive"],
            "car",
            ["car", "baggage", "riders"],
            "budget",
        ),
        (
            "fitness",
            ["minutes", "place", "equipment"],
            "format",
            ["place", "noise", "partner"],
            "equipment",
        ),
        (
            "shopping",
            ["size", "budget", "item"],
            "color",
            ["returns", "deadline", "width"],
            "brand",
        ),
        (
            "meeting",
            ["room", "start", "topic"],
            "material",
            ["format", "organizer", "agenda"],
            "duration",
        ),
    ],
)
@pytest.mark.parametrize(
    "variant", ["base", "update", "switch", "expired", "revoke", "noise"]
)
def test_profile(
    scene: SceneName,
    fields: list[str],
    bonus: str,
    switched: list[str],
    other_bonus: str,
    variant: Variant,
) -> None:
    task = fixture(Demo(scene=scene, variant=variant, count=1)).task
    if variant == "switch":
        fields, bonus = switched, other_bonus
    goal = interpret(task)
    assert goal.required == fields
    assert goal.optional == [bonus]
    assert not goal.unclear
    assert all(goal.reasons[k] for k in [*fields, bonus])
    papers = propose(task, goal)
    assert len(papers) == 1
    paper = papers[0]
    assert paper.fields == fields and paper.bonus == [bonus]
    assert paper.question and not alignment_issue(
        dict(
            family=scene, recipient=task.recipient, purpose=task.purpose, fields=fields
        ),
        paper.question,
    )
    report = describe(task, goal, papers)
    assert report["missing_evidence"] == (
        [fields[0]] if variant in {"expired", "revoke"} else []
    )


def test_semantic_change_without_keyword_change() -> None:
    base = request("请在家安排力量训练")
    rephrase = request("我今天居家做抗阻锻炼")
    other = request("请在家安排拉伸训练")
    goals = [interpret(t) for t in (base, rephrase, other)]
    assert [g.activity for g in goals] == ["strength", "strength", "mobility"]
    assert all(g.required == ["place"] and g.expected == {"place": "家"} for g in goals)
    assert propose(base, goals[0]) == propose(rephrase, goals[1])
    assert propose(base, goals[0]) != propose(other, goals[2])


@pytest.mark.parametrize(
    ("text", "required", "optional", "forbidden"),
    [
        ("在家，之前说的不许跳也得算数", ["place", "mode"], [], []),
        ("在家，取消上次不跳的限制", ["place"], [], []),
        ("在家，之前不跳。今天独练。", ["place", "partner"], [], []),
        ("在家，上回两个人，今天独练", ["place", "partner"], [], []),
        ("在家，一个人更好，有搭档也行", ["place"], ["partner"], []),
        ("在家，不要跳，别分享我的器材记录", ["place", "mode"], [], ["equipment"]),
        ("必须独练。之前的训练地点不要披露。", ["partner"], [], ["place"]),
        ("在家练。假设有哑铃就用哑铃。", ["place"], [], []),
        ("在家安静独练，弹力带可选", ["place", "noise", "partner"], ["equipment"], []),
        ("在家练，最好能分组提示", ["place"], ["format"], []),
    ],
)
def test_clause_scope(
    text: str, required: list[str], optional: list[str], forbidden: list[str]
) -> None:
    goal = interpret(request(text))
    assert (goal.required, goal.optional, goal.forbidden, goal.unclear) == (
        required,
        optional,
        forbidden,
        [],
    )
    if "mode" in required:
        assert goal.expected["mode"] == "无跳跃"
        assert "跳" in goal.reasons["mode"]


@pytest.mark.parametrize(
    ("brief", "key"),
    [
        ("帮我安排一下", "goal"),
        ("请延续上次要求", "history"),
        ("在家练，时间还没定", "minutes"),
        ("在家或者在健身房训练", "place"),
        ("力量还是拉伸，在家练", "activity"),
        ("在家练，必须用哑铃", "equipment"),
        ("请在家安排练习，同时禁止披露训练地点", "place"),
        ("在家，只能练20分钟", "minutes"),
        ("在家，45分钟，30分钟", "minutes"),
    ],
)
def test_no_fabricated_paper(brief: str, key: str) -> None:
    task = request(brief)
    goal = interpret(task)
    assert key in goal.unclear
    assert not propose(task, goal)
    report = describe(task, goal, [])
    assert report["failure"] == "clarify" and key in report["clarify"]


def test_operator_constraints_and_explicit_inheritance() -> None:
    task = fixture(Demo(variant="update")).task
    assert task.previous_at
    spec = Requirements(
        source="confirmed",
        confirmed_at=task.previous_at,
        required=["mode", "place"],
        optional=["format"],
        forbidden=["equipment"],
        expected={"mode": "无跳跃"},
    )
    task = Task.model_validate(
        dict(
            task.model_dump(),
            previous_requirements=spec,
            previous_brief=None,
            brief="沿用上次要求，取消不跳限制，今天独练",
        )
    )
    goal = interpret(task)
    assert goal.required == ["place", "partner"] and goal.expected == {
        "partner": "单人"
    }
    assert goal.optional == ["format"] and goal.forbidden == ["equipment"]
    assert spec.source in goal.reasons["place"]
    active = Task.model_validate(dict(task.model_dump(), brief="", requirements=spec))
    explicit = interpret(active)
    assert explicit.required == ["place", "mode"] and explicit.expected == spec.expected
    assert not explicit.unclear
    active.requirements = spec.model_copy(update={"expected": {"place": "公园"}})
    assert interpret(active).unclear == ["place"]


def test_fact_and_preference_availability() -> None:
    task = fixture(
        Demo(variant="update", brief="在家，从45分钟改为20分钟，最好分组提示")
    ).task
    goal = interpret(task)
    assert not goal.unclear and goal.expected["minutes"] == "20"
    assert "20" not in (propose(task, goal)[0].question or "")
    other = task.model_copy(update={"principal": "other"})
    papers = propose(other, interpret(other))
    assert papers[0].bonus == []
    assert describe(other, interpret(other), papers)["missing_evidence"] == [
        "minutes",
        "place",
        "format",
    ]


def test_pool_replacement_and_explicit_proposals() -> None:
    preview = fixture(Demo(variant="base"))
    task = preview.task
    baseline = propose(task, interpret(task))
    preview.candidates.clear()
    assert propose(preview.task, interpret(preview.task)) == baseline
    supplied = [Paper(id="only", fields=["format"], question="任意题干")]
    task.proposals = supplied
    external = propose(task, interpret(task))
    assert external == supplied
    report = describe(task, interpret(task), external)
    assert report["uncovered"] == ["minutes", "place", "equipment"]


@pytest.mark.parametrize("limit", [1, 2, 50, 56])
def test_distinct_scoring_decisions(limit: int) -> None:
    keys = list(PROFILES["fitness"].labels)
    task = fixture(
        Demo(
            variant="base",
            count=limit,
            confirmed={
                key: "required" if i == 0 else "optional" for i, key in enumerate(keys)
            },
        )
    ).task
    goal = interpret(task)
    papers = propose(task, goal)
    assert len(papers) == len({tuple(q.bonus) for q in papers}) == limit
    assert all(q.fields == ["minutes"] for q in papers)
    assert papers[0].bonus == keys[1:]
    single = request("在家练")
    single.count = limit
    goal = interpret(single)
    variants = propose(single, goal)
    assert len(variants) == 1
    assert describe(single, goal, variants)["distinct_possible"] == 1


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("在家练，最多二十分钟", "minutes"),
        ("在家，至少60分钟", "minutes"),
        ("在家，0分钟", "minutes"),
        ("在家，30到60分钟", "minutes"),
        ("在家，20分钟以内，每次至少半小时", "minutes"),
        ("在家练，不要用弹力带", "equipment"),
        ("今天不在家练", "place"),
        ("在家练，之前的时长不确定但仍要保留", "minutes"),
    ],
)
def test_reject_unresolved_limits(text: str, key: str) -> None:
    goal = interpret(request(text))
    assert key in goal.unclear


@pytest.mark.parametrize(
    ("text", "required", "optional"),
    [
        ("在家练，最多一小时", ["minutes", "place"], []),
        ("在家练，至少半个小时", ["minutes", "place"], []),
        ("在家练时不超过四十五分钟", ["minutes", "place"], []),
        ("在家练，哑铃不是必须", ["place"], ["equipment"]),
        ("在家练，哑铃不是硬性要求", ["place"], ["equipment"]),
        ("在家，想自己练，不一定要找搭档", ["place", "partner"], []),
        ("在家练，最好独练但双人也行", ["place"], ["partner"]),
        ("在家，有弹力带，能用上最好", ["place"], ["equipment"]),
        ("在家，假如要去健身房，那就用杠铃", ["place"], []),
        ("在家，旧的训练时长已过期", ["place"], []),
    ],
)
def test_scoped_limits(text: str, required: list[str], optional: list[str]) -> None:
    goal = interpret(request(text))
    assert not goal.unclear
    assert (goal.required, goal.optional) == (required, optional)
    assert "minutes" not in goal.expected


def test_explicit_previous_preference_stays_soft() -> None:
    task = fixture(Demo(variant="switch", brief="在家练，分组提示照旧")).task
    goal = interpret(task)
    assert goal.required == ["place"] and goal.optional == ["format"]
    assert "最好" in goal.reasons["format"]
    task.brief = "在家练"
    assert not interpret(task).optional


@pytest.mark.parametrize(
    ("scene", "brief", "key", "wanted"),
    [
        ("breakfast", "核对地址和燕麦奶", "milk", "燕麦奶"),
        ("ride", "乘车人数1人，确认上车点", "riders", "1 人"),
        ("shopping", "选购41码，预算500元", "size", "41"),
        ("meeting", "会议时长半小时，开始时间10:30", "duration", "30 分钟"),
    ],
)
def test_explicit_values_are_not_factual_answers(
    scene: SceneName, brief: str, key: str, wanted: str
) -> None:
    task = fixture(Demo(scene=scene, variant="base", brief=brief)).task
    goal = interpret(task)
    assert not goal.unclear
    assert goal.expected[key] == wanted
    assert wanted not in (propose(task, goal)[0].question or "")


def test_late_fact_is_not_current_permission() -> None:
    task = fixture(Demo(variant="update", brief="在家，今天只有20分钟")).task
    assert task.previous_at
    prior = task.model_copy(update={"at": task.previous_at})
    assert "minutes" in interpret(prior).unclear
    assert not interpret(task).unclear


def test_multiple_external_papers_cannot_launder_coverage() -> None:
    task = fixture(Demo(variant="base")).task
    task.proposals = [
        Paper(id="one", fields=["minutes"]),
        Paper(id="two", fields=["equipment", "place"]),
        Paper(id="three", fields=["place", "equipment"]),
    ]
    goal = interpret(task)
    papers = propose(task, goal)
    assert len(papers) == 3
    report = describe(task, goal, papers)
    assert report["duplicate_count"] == 1 and report["complete_hard_scope"] == 0


@pytest.mark.parametrize(
    ("veto", "key"),
    [
        ("不要把训练时长发给别人", "minutes"),
        ("训练地点不要使用", "place"),
        ("别把地点告诉别人", "place"),
        ("别把我的可用器材告诉第三方", "equipment"),
        ("不允许使用地点信息", "place"),
        ("别传我的位置", "place"),
        ("不要使用以前的训练地点", "place"),
        ("千万别把我的训练时长透露给其他应用", "minutes"),
        ("撤销可用时长的授权", "minutes"),
        ("不得分享可用器材信息", "equipment"),
    ],
)
def test_non_disclosure_overrides_other_requests(veto: str, key: str) -> None:
    task = request("今天独练，" + veto)
    goal = interpret(task)
    assert goal.forbidden == [key] and goal.required == ["partner"]
    assert all(key not in q.fields + q.bonus for q in propose(task, goal))
    task.brief += "。同时要求核对" + PROFILES["fitness"].labels[key]
    conflict = interpret(task)
    assert key in conflict.forbidden and key in conflict.unclear
    assert not propose(task, conflict)


@pytest.mark.parametrize(
    ("text", "required", "optional"),
    [
        ("在家有弹力带可用，最好用上", ["place"], ["equipment"]),
        ("在家练，最好有器材但也可徒手", ["place"], ["equipment"]),
        ("在家练，别发出声响", ["place", "noise"], []),
        ("在家，用弹力带，别出现跳跃动作", ["place", "equipment", "mode"], []),
        ("在家，假设要去健身房，那么带上哑铃", ["place"], []),
    ],
)
def test_scope_boundaries(text: str, required: list[str], optional: list[str]) -> None:
    goal = interpret(request(text))
    assert not goal.unclear
    assert (goal.required, goal.optional) == (required, optional)
    if "mode" in required:
        assert goal.expected["mode"] == "无跳跃"


def test_implicit_constraint_requires_a_previous_target() -> None:
    goal = interpret(request("在家练，之前的限制仍然适用"))
    assert "history" in goal.unclear


def test_negative_duration_is_not_a_confirmed_value() -> None:
    task = fixture(Demo(variant="update", brief="在家，今天20分钟，不是45分钟")).task
    goal = interpret(task)
    assert not goal.unclear and goal.expected["minutes"] == "20"


def test_unattainable_preference_does_not_reward_a_different_value() -> None:
    task = request("在家，最好用哑铃")
    goal = interpret(task)
    assert goal.required == ["place"] and goal.optional == ["equipment"]
    assert not goal.unclear
    papers = propose(task, goal)
    assert papers[0].bonus == []
    assert describe(task, goal, papers)["unmatched_preferences"] == ["equipment"]
