"""Auditable synthetic pairs and a controlled sensitivity grid. No student data."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from dbe.context_profiles import PROFILES, SceneName
from dbe.portfolio33 import Pair, Prior, compare, component_direct, freeze
from dbe.wire import digest

# Each role assignment is fixed before comparing any approach.
# Two core checks, two jointly useful checks, two overlapping checks, one
# standalone challenger and one prohibited field cover the registered set of 8.
ROLES: dict[SceneName, tuple[str, ...]] = {
    "breakfast": (
        "address",
        "deadline",
        "note",
        "contact",
        "milk",
        "flavor",
        "budget",
        "invoice",
    ),
    "ride": (
        "pickup",
        "destination",
        "car",
        "baggage",
        "budget",
        "route",
        "arrive",
        "riders",
    ),
    "fitness": (
        "minutes",
        "focus",
        "equipment",
        "place",
        "mode",
        "noise",
        "partner",
        "format",
    ),
    "shopping": (
        "size",
        "item",
        "width",
        "returns",
        "brand",
        "color",
        "deadline",
        "budget",
    ),
    "meeting": (
        "room",
        "start",
        "material",
        "agenda",
        "topic",
        "organizer",
        "duration",
        "format",
    ),
}
STRATEGIES = ("direct", "greedy", "limit_1", "limit_50", "component_dp", "oracle")


def example(
    scene: SceneName,
    mode: str = "joint",
    *,
    spare: int = 2,
    pair_cost: int = 1,
    delta: int = 6,
) -> Prior:
    a, b, x, y, u, v, w, blocked = ROLES[scene]
    if mode not in {"additive", "joint", "overlap", "mixed"}:
        raise ValueError("unknown comparison")
    pairs = []
    if mode in {"joint", "mixed"}:
        pairs.append(Pair(left=x, right=y, delta=delta))
    if mode in {"overlap", "mixed"}:
        pairs.append(Pair(left=u, right=v, delta=-delta))
    units = {k: 1 for k in ROLES[scene]}
    units[x] = units[y] = pair_cost
    return Prior(
        scene=scene,
        required=[a, b],
        optional=[x, y, u, v, w],
        forbidden=[blocked],
        available=list(PROFILES[scene].labels),
        max_units=2 + spare,
        units=units,
        values={a: 5, b: 5, x: 1, y: 1, u: 3, v: 3, w: 2, blocked: 6},
        interactions=pairs,
    )


def cap_stress() -> Prior:
    # Three disjoint positive bundles. A 50-plan prefix need not test all six checks together.
    return Prior(
        scene="meeting",
        required=["start"],
        optional=[
            "room",
            "format",
            "material",
            "agenda",
            "topic",
            "organizer",
            "duration",
        ],
        available=list(PROFILES["meeting"].labels),
        max_units=7,
        values={k: 1 for k in PROFILES["meeting"].labels},
        interactions=[
            Pair(left=x, right=y, delta=6)
            for x, y in [
                ("room", "format"),
                ("material", "agenda"),
                ("topic", "organizer"),
            ]
        ],
    )


def run() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for scene in ROLES:
        for mode in ("additive", "joint", "overlap", "mixed"):
            # delta is irrelevant without interactions. Do not overweight repeated baselines.
            for delta in [6] if mode == "additive" else [2, 4, 6]:
                for pair_cost in (1, 2, 3):
                    for spare in (0, 1, 2, 3, 4, 5, 6):
                        p = example(
                            scene, mode, spare=spare, pair_cost=pair_cost, delta=delta
                        )
                        results = compare(p)
                        dp = component_direct(p)
                        dp["regret"] = results["oracle"]["score"] - dp["score"]
                        if dp["regret"]:
                            raise AssertionError("factorized solver mismatch")
                        results["component_dp"] = dp
                        if (
                            results["limit_50"]["regret"]
                            or results["limit_1"]["score"] != results["direct"]["score"]
                        ):
                            raise AssertionError(
                                "small-space search or baseline mismatch"
                            )
                        if mode == "additive" and (
                            results["direct"]["regret"]
                            or results["limit_50"]["rated"] != 1
                        ):
                            raise AssertionError("unnecessary non-additive search")
                        rows.append(
                            dict(
                                scene=scene,
                                mode=mode,
                                delta=delta if mode != "additive" else 0,
                                pair_cost=pair_cost,
                                spare=spare,
                                partial_subsets=dp["partial"],
                                transitions=dp["transitions"],
                                results={
                                    k: {
                                        f: results[k][f]
                                        for f in (
                                            "score",
                                            "cost",
                                            "regret",
                                            "rated",
                                            "optional",
                                        )
                                    }
                                    for k in STRATEGIES
                                },
                            )
                        )
    summary = {}
    for mode in ("all", "additive", "joint", "overlap", "mixed"):
        group = [r["results"] for r in rows if mode == "all" or r["mode"] == mode]
        summary[mode] = dict(
            n=len(group),
            by_strategy={
                s: dict(
                    optimal=sum(r[s]["regret"] == 0 for r in group),
                    regret_total=sum(r[s]["regret"] for r in group),
                    regret_max=max(r[s]["regret"] for r in group),
                    rated_total=sum(r[s]["rated"] for r in group),
                    rated_max=max(r[s]["rated"] for r in group),
                )
                for s in STRATEGIES
            },
            gains_over_direct=dict(
                sorted(
                    Counter(
                        r["limit_50"]["score"] - r["direct"]["score"] for r in group
                    ).items()
                )
            ),
        )
    stress = cap_stress()
    return dict(
        version="portfolio/3.3",
        scope="synthetic_prior_utility_only",
        dispatch_allowed=False,
        summary=summary,
        component_work=dict(
            partial_subsets=sum(row["partial_subsets"] for row in rows),
            transitions=sum(row["transitions"] for row in rows),
        ),
        grid_sha256=digest(rows),
        grid=rows,
        examples={scene: freeze(example(scene)).inspect() for scene in ROLES},
        limitation=dict(
            prior=stress.model_dump(),
            comparison=compare(stress),
            component_dp=component_direct(stress),
            limit_128=freeze(stress, limit=128).inspect()["selected"],
        ),
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, sort_keys=True, indent=2))
