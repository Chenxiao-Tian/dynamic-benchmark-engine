"""Run a controlled interaction experiment using the actual local D1/D2/E."""

import json
from collections import Counter
from typing import Any

from dbe.context_demo import fixture
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_provider import provide
from dbe.context_types import Demo
from dbe.dual33 import review, seal
from dbe.portfolio33 import Pair, Prior, compare
from dbe.wire import digest

# hard, linked bonuses, separate helpful bonuses, one banned field.
CASES: dict[SceneName, tuple[str, str, str, str, str]] = {
    "fitness": (
        "minutes place",
        "equipment focus",
        "format partner noise",
        "mode",
        "当器材和训练部位同时可用时，可以筛选匹配的动作。",
    ),
    "breakfast": (
        "address deadline",
        "contact note",
        "milk flavor budget",
        "invoice",
        "交接方式和备注一起给出时，可判断是否需要按门铃。",
    ),
    "ride": (
        "pickup destination",
        "baggage riders",
        "car route arrive",
        "budget",
        "行李量和乘客数同时明确时，才能估算所需车内空间。",
    ),
    "meeting": (
        "room start",
        "agenda duration",
        "topic material format",
        "organizer",
        "议程和会议时长同时明确时，可以给环节分配时间。",
    ),
    "shopping": (
        "item budget",
        "size width",
        "returns color deadline",
        "brand",
        "鞋码和脚宽同时明确时，可以筛选合适的鞋楦。",
    ),
}


def sample(scene: SceneName, delta: int, cap: int, late: bool = False):
    hard, pair, other, deny, _ = CASES[scene]
    keys = hard.split() + pair.split() + other.split()
    roles = {
        **dict.fromkeys(keys, "optional"),
        **dict.fromkeys(hard.split(), "required"),
        deny: "forbidden",
    }
    x = fixture(
        Demo.model_validate(
            dict(
                scene=scene,
                variant="base",
                count=1,
                confirmed=roles,
                revoke_before_delivery=late,
            )
        )
    )
    x.candidates = []
    p = Prior(
        scene=scene,
        required=hard.split(),
        optional=keys[2:],
        forbidden=[deny],
        available=keys,
        values=dict(zip(keys[2:], [1, 1, 3, 3, 2], strict=True)),
        max_units=cap,
        interactions=[Pair(left=keys[2], right=keys[3], delta=delta)] if delta else [],
    )
    return x, p, keys


def play(scene: SceneName, delta: int, cap: int, late: bool = False) -> dict[str, Any]:
    x, p, keys = sample(scene, delta, cap, late)
    out: dict[str, Any] = {}
    supplies = []

    def supplier(req):
        # Supplier gets the same seven source keys for both strategies.
        assert sorted(req.allowed) == sorted(keys)
        supplies.append(digest(req.model_dump(exclude={"binding": {"trace_id"}})))
        return provide(req)

    locks = {
        limit: seal(x.task, p, allowed=keys, limit=limit) for limit in [1, 50, None]
    }
    for limit in locks:
        r = review(
            x, p, allowed=keys, limit=limit, expected=locks[limit], provider=supplier
        )
        assert not r["dispatch_allowed"]
        if cap < 2:
            assert r["status"] == "abstain"
        elif late:
            assert r["status"] == "blocked" and not r["projection"]
        else:
            assert r["status"] == "shadow"
            assert set(r["projection"]) == set(
                p.required + r["choice"]["selected"]["optional"]
            )
        out["exact" if limit is None else str(limit)] = r
    assert len(set(supplies)) <= 1
    assert len(supplies) == (0 if cap < 2 else 3)
    assert out["exact"]["projection"] == out["50"]["projection"]
    assert out["exact"]["proofs"] == out["50"]["proofs"]
    comparison = compare(p)
    assert comparison["limit_50"]["regret"] in (0, None)
    return dict(
        scene=scene,
        delta=delta,
        cap=cap,
        late=late,
        labels=PROFILES[scene].labels,
        scenario=CASES[scene][-1],
        status=out["50"]["status"],
        calls=len(supplies),
        supply_digests=supplies,
        arms=out,
        comparison=comparison,
    )


def panel() -> dict[str, Any]:
    rows = [
        play(scene, delta, cap, late)
        for scene in CASES
        for delta in [0, 4, 6, 9]
        for cap in [1, 2, 3, 4, 5, 7]
        for late in [False, True]
    ]
    return dict(
        synthetic_only=True,
        external_calls=0,
        production_approved=False,
        entries=len(rows),
        counts=dict(Counter(r["status"] for r in rows)),
        changed_projection=sum(
            r["arms"]["1"]["projection"] != r["arms"]["50"]["projection"] for r in rows
        ),
        business_outcomes=None,
        rows=rows,
    )


if __name__ == "__main__":
    print(json.dumps(panel(), ensure_ascii=False, sort_keys=True))
