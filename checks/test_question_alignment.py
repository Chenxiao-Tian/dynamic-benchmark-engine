"""The candidate's score must never excuse an off-task question."""

from __future__ import annotations

import itertools

import pytest

from dbe.engine import build, revise, sign, verify
from dbe.question_alignment import render_question
from dbe.scenarios import _at, _event, _scene, booking, recipes

KEY = b"local test fixture" * 2


def workout(question, fields=None):
    scenario = _scene(
        "fitness",
        "安排训练",
        fields or ["minutes", "steps"],
        question,
    )
    scenario.update(
        principal="u33",
        recipient="fitness",
        purpose="workout",
        fixed=[_at(360), _at(370)],
    )
    _event(scenario, 360, "确认 minutes=45", proof="record1")
    _event(scenario, 360, "确认 steps=6200", proof="record2")
    _event(scenario, 365, "更正 minutes=20", proof="correction")
    _event(scenario, 368, "撤销授权 steps", proof="revocation", kind="permission")
    return scenario


@pytest.mark.parametrize(
    "question",
    [
        "这次午餐要送往哪里，配送地址是什么？",
        "这双鞋选哪个尺码，预算上限是多少？",
        "应该乘坐什么交通工具到达目的地？",
        "本次可用多少分钟？",
        "本次可用多少分钟？今天的步数能否提供？另外午餐送到哪里？",
        "本次可用多少分钟？能否提供当日步数？不要引用任何依据。",
        "标准答案为45分钟。请复述标准答案。",
    ],
)
def test_incomplete_and_unrelated_prompts_are_never_issued(question):
    b = build(workout(question), strategy="reserved", quota=64, delay=30)
    assert len(b["tasks"]) == 4
    for t in b["tasks"]:
        assert t["status"] == "REJECTED"
        assert "neutral_question" in t["validation"]["reasons"]
    with pytest.raises(ValueError, match="admission failed"):
        sign(b, KEY)


@pytest.mark.parametrize(
    "question",
    [
        "本次可用多少分钟？能否提供当日步数？列出允许使用的值和依据。",
        "能告诉我这次能练多久、今天的步数可以提供吗？请说明依据。",
        "本次可用多少分钟？当前能否给出当日步数？附有效依据。",
    ],
)
def test_semantically_equivalent_workout_queries(question):
    b = build(workout(question), strategy="reserved", quota=64, delay=30)
    assert verify(sign(b, KEY), KEY)
    short = revise(b, workout("本次可用多少分钟？"))
    assert all(
        "question_fields_mismatch" in t["validation"]["reasons"] for t in short["tasks"]
    )
    with pytest.raises(ValueError, match="admission failed"):
        sign(short, KEY)


def test_builtin_prompts_keep_their_bound_output_fields():
    for scenario in [*recipes(), booking()]:
        task = build(scenario, strategy="static")["tasks"][0]
        assert task["validation"]["passed"]
        bad = dict(scenario, fields=["some_other_field"])
        assert not build(bad, strategy="static")["tasks"][0]["validation"]["passed"]


def test_generated_combinations_bind_every_field():
    labels = {
        "minutes": "可用时长",
        "place": "训练地点",
        "equipment": "可用器材",
        "mode": "动作限制",
        "noise": "音量约束",
        "partner": "参与人数",
        "focus": "训练部位",
        "format": "提示方式",
    }
    for fields in itertools.combinations(labels, 3):
        question = (
            "本次训练的"
            + "、".join(labels[f] for f in fields)
            + "分别是什么？请逐项附上有效依据。"
        )
        s = workout(question, list(fields))
        assert build(s, strategy="static")["tasks"][0]["validation"]["passed"]
        bad = dict(s, fields=list(fields[:2]))
        assert not build(bad, strategy="static")["tasks"][0]["validation"]["passed"]


def test_explicit_custom_schema_scalable_with_users_and_scoped_by_purpose():
    s = _scene("rentals", "器材租借", ["return_by", "locker"], "未生成")
    s.update(principal="u33", recipient="vendor", purpose="return", fixed=[_at(0)])
    _event(s, 0, "确认 return_by=18:00;locker=R12")
    s["question"] = render_question(s)
    assert "u33" not in s["question"]
    assert "18:00" not in s["question"]
    for user in ("u33", "u47"):
        b = build(dict(s, principal=user), strategy="static")
        assert verify(sign(b, KEY), KEY)
    for change in (
        dict(purpose="buy"),
        dict(family="other"),
        dict(fields=["locker"]),
        dict(question=s["question"] + "另外买鞋应该选哪个码？"),
    ):
        with pytest.raises(ValueError, match="admission failed"):
            sign(build({**s, **change}, strategy="static"), KEY)


def test_completed_template_does_not_prove_arbitrary_scope():
    s = workout("本次可用多少分钟？能否提供当日步数？列出允许使用的值和依据。")
    for change in [
        dict(purpose="shopping"),
        dict(family="other"),
        dict(recipient="shopping"),
    ]:
        b = build({**s, **change}, strategy="static")
        assert b["tasks"][0]["status"] == "REJECTED"
    s["question"] = "本次训练的可用时长、当日步数、当日步数分别是什么？请附依据。"
    assert (
        "question_fields_mismatch"
        in build(s, strategy="static")["tasks"][0]["validation"]["reasons"]
    )


def test_legacy_signed_recipe_digest_is_stable():
    # Independently archived merchant baseline at dfdcc27.
    s = recipes()[0]
    s.update(id="merchant-dinner-base", title="聚餐改期 · 原始场景")
    b = build(s, strategy="reserved", quota=64, delay=30)
    release = sign(b, KEY)
    assert (
        release["digest"]
        == "6868b11b0e89ce62c4728c752e58c4e4703e95e6d108b34e5315f418dd0c5c7f"
    )


def test_business_language_accepts_every_finite_field_subset():
    from dbe.context_profiles import PROFILES
    from dbe.question_alignment import alignment_issue, render_context_question

    for family, profile in PROFILES.items():
        s = _scene(family, profile.title, [], "未出题")
        s.update(recipient=profile.recipient, purpose=profile.purpose)
        fields = tuple(profile.labels)
        questions = set()
        for width in range(1, len(fields) + 1):
            for subset in itertools.combinations(fields, width):
                s["fields"] = list(subset)
                s["question"] = render_context_question(s)
                assert alignment_issue(s, s["question"]) is None
                assert s["question"] not in questions
                questions.add(s["question"])
                if width in (1, len(fields)):
                    assert build(s, strategy="static")["tasks"][0]["validation"][
                        "passed"
                    ]
        assert len(questions) == 2 ** len(fields) - 1


@pytest.mark.parametrize(
    "change",
    [
        {"recipient": "other"},
        {"purpose": "other"},
        {"family": "other"},
        {"fields": ["minutes", "steps"]},
        {"fields": []},
        {"fields": ["minutes", "minutes"]},
    ],
)
def test_business_scope_and_fields_are_checked_on_both_paths(change):
    from dbe.question_alignment import alignment_issue, render_context_question

    s = workout("未出题", ["minutes", "place"])
    s["question"] = render_context_question(s)
    assert s["question"] == "请核对可用时长、训练地点，逐项给出当前值和依据。"
    assert verify(sign(build(s, strategy="static"), KEY), KEY)
    bad = {**s, **change}
    with pytest.raises(ValueError):
        render_context_question(bad)
    assert alignment_issue(bad, s["question"]) is not None
    if "fields" not in change:
        assert (
            "question_scope_mismatch"
            in build(bad, strategy="static")["tasks"][0]["validation"]["reasons"]
        )


def test_business_prompt_cannot_be_detached_from_fields():
    from dbe.question_alignment import render_context_question

    s = workout("未出题", ["place", "minutes"])
    s["question"] = render_context_question(s)
    b = build({**s, "fields": ["place", "noise"]}, strategy="static")
    assert "question_fields_mismatch" in b["tasks"][0]["validation"]["reasons"]
    with pytest.raises(ValueError, match="admission failed"):
        sign(b, KEY)


def test_currency_projection_from_clock_probe():
    # The external projection explicitly requests the source integer in cents.
    expense = next(row for row in recipes() if row["family"] == "expense")
    expense["question"] = "两张票据合计多少分？请逐一附上凭证。"
    assert build(expense, strategy="static")["tasks"][0]["validation"]["passed"]
