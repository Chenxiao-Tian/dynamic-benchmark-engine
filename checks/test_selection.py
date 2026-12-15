"""Business constraints, independent of scoring labels and student identity."""

from dbe.selection import choose_fields, plan_fitness

REQUEST = (
    "今天在家练力量，必须全程安静，也别安排需要搭档的动作。有弹力带可用，能用上最好。"
)


def test_hard_before_soft_and_noise():
    p = plan_fitness(REQUEST, "strength")
    assert set(p["selected"]) == {"partner", "place", "noise"}
    assert set(p["optional"]) == {"equipment"}
    assert len({frozenset(q["fields"]) for q in p["papers"]}) == 50
    assert sum(q["selected"] for q in p["papers"]) == 1
    assert (
        plan_fitness("上一次的器材、训练地点和时间都不必参考。" + REQUEST, "strength")[
            "selected"
        ]
        == p["selected"]
    )
    assert plan_fitness(REQUEST, "strength", 1)["selected"] == p["selected"]


def test_selection_never_silently_relaxes_needs():
    p = plan_fitness(REQUEST, "strength")
    missing = ("place", "noise", "equipment", "minutes")
    acceptable = ("noise", "partner", "place", "mode")
    preferred = ("noise", "partner", "place", "equipment")
    for pool in [[missing, acceptable, preferred], [preferred, acceptable, missing]]:
        assert choose_fields(p, pool) == preferred
    assert choose_fields(p, [missing]) is None
    assert choose_fields(p, [missing], direct=True) == missing
    assert choose_fields(plan_fitness("暂时没想好", "mixed"), [acceptable]) is None
