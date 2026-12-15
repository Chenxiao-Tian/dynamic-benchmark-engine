from copy import deepcopy

from dbe.context import prepare
from dbe.context_demo import fixture
from dbe.context_types import Demo
from dbe.package_review import select_package


def setup_case():
    x = fixture(Demo())
    p = prepare(x.task)
    p["plan_id"] = p["decision_id"]
    return x, p


def test_whole_before_projection():
    x, p = setup_case()
    r = select_package(x.task, p, x.candidates)
    assert r == select_package(x.task, p, x.candidates[::-1])
    assert r["winner"] == "C04" and r["projection"] == {
        "place": "家",
        "equipment": "弹力带",
        "minutes": "20",
        "format": "分组提示",
    }
    rows = {c["id"]: c for c in r["packages"]}
    assert rows["C04"]["score"] == rows["C06"]["score"] == 32
    assert not rows["C01"]["eligible"]
    assert not rows["C05"]["eligible"] and rows["C05"]["missing"] == ["minutes"]
    c = deepcopy(x.candidates[5])
    c.fields["partner"].value = "unverified"
    assert select_package(x.task, p, [c])["status"] == "abstain"
    assert not select_package(x.task, p, [c])["projection"]
    c = deepcopy(x.candidates[3])
    c.entity = "other"
    assert not select_package(x.task, p, [c])["winner"]
    assert select_package(x.task, p, [])["status"] == "abstain"
    assert select_package(x.task, p, x.candidates * 2)["status"] == "blocked"


def test_stale_reference_or_forbidden():
    x, p = setup_case()
    assert (
        select_package(
            x.task, dict(p, optional=[], forbidden=["format"]), [x.candidates[3]]
        )["status"]
        == "abstain"
    )
    assert (
        select_package(x.task, dict(p, optional=[]), x.candidates)["packages"][0][
            "score"
        ]
        == 30
    )
    p["reference"]["minutes"]["value"] = "45"
    assert select_package(x.task, p, x.candidates)["status"] == "blocked"
    assert (
        select_package(x.task, dict(p, status="clarify"), x.candidates)["winner"]
        is None
    )
