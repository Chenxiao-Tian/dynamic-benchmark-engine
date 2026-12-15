"""Reproduce anonymous D1 enumeration costs and same-service projection parity.

Run from the source root with python -m checks.test_r32_delivery_design.
Both arms use this checkout. Only the D1 combination order is replaced.
No labels, privileged task details or grades are supplied to D1.
"""

import json
from collections.abc import Iterator
from itertools import combinations, islice
from typing import Any, cast
from unittest.mock import patch

from dbe import context_provider
from dbe.context_demo import fixture
from dbe.context_flow import run
from dbe.context_profiles import PROFILES, SceneName
from dbe.context_types import Demo

Row = dict[str, Any]


def _legacy(fields: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    """Unchanged ordering from R3.1 79d397f, retained for comparison."""
    if not fields:
        return
    yield fields
    size = len(fields)
    if size > 1:
        yield from combinations(fields, size - 1)
    seen: set[tuple[str, ...]] = set()
    widths = sorted(range(1, size - 1), key=lambda n: (abs(2 * n - size), n))
    for width in widths:
        for start in range(size):
            subset = tuple(sorted((fields + fields)[start : start + width]))
            if subset not in seen:
                seen.add(subset)
                yield subset
    for width in widths:
        for subset in combinations(fields, width):
            if subset not in seen:
                yield subset


def inventory(size: int) -> Row:
    fields = tuple(str(i) for i in range(size))
    order = list(context_provider._sets(fields))
    assert len(order) == len(set(order)) == (1 << size) - 1
    assert all(
        t and tuple(sorted(set(t))) == t and set(t) <= set(fields) for t in order
    )
    before = list(islice(_legacy(fields), 24))
    after = order[:24]
    assert len(before) == len(after)
    assert before[: size + 1] == after[: size + 1]
    classes: list[Row] = []
    for width in range(1, size + 1):
        pairs = [
            tuple(
                min(len(t) for t in pool if set(s) <= set(t))
                for pool in (before, after)
            )
            for s in combinations(fields, width)
        ]
        classes.append(
            dict(
                requested=width,
                subsets=len(pairs),
                smaller=sum(b < a for a, b in pairs),
                larger=sum(b > a for a, b in pairs),
                same=sum(b == a for a, b in pairs),
                selected_before=sum(a for a, _ in pairs),
                selected_after=sum(b for _, b in pairs),
            )
        )
    return dict(
        domain=size,
        candidates=len(after),
        copied_before=sum(map(len, before)),
        copied_after=sum(map(len, after)),
        widths=classes,
    )


def compare() -> Row:
    rows = [inventory(n) for n in range(1, 9)]
    widths = [w for row in rows for w in row["widths"]]
    examples: list[Row] = []
    for scene in PROFILES:
        for mode in ("base", "update", "switch"):
            req = fixture(Demo(scene=cast(SceneName, scene), variant=mode, count=1))
            with patch.object(context_provider, "_sets", _legacy):
                before = run(req.model_copy(deep=True))
            after = run(req.model_copy(deep=True))
            left, right = before.permit, after.permit
            assert left and right
            examples.append(
                dict(
                    scene=scene,
                    variant=mode,
                    same_plan=left.plan == right.plan,
                    same_projection=left.projection == right.projection,
                    same_citations=all(
                        k in right.packet.fields
                        and left.packet.fields[k] == right.packet.fields[k]
                        for k in left.projection
                    ),
                    selected_before=len(left.packet.fields),
                    selected_after=len(right.packet.fields),
                    copied_before=sum(
                        len(r["fields"]) for r in before.internal["packages"]
                    ),
                    copied_after=sum(
                        len(r["fields"]) for r in after.internal["packages"]
                    ),
                )
            )
    return dict(
        mode="synthetic_D1_only",
        budget=24,
        local_dispatches=0,
        inventory=rows,
        all_subsets={
            key: sum(w[key] for w in widths)
            for key in (
                "subsets",
                "smaller",
                "larger",
                "same",
                "selected_before",
                "selected_after",
            )
        },
        examples=examples,
        aggregate={
            key: sum(e[key] for e in examples)
            for key in (
                "same_plan",
                "same_projection",
                "same_citations",
                "selected_before",
                "selected_after",
                "copied_before",
                "copied_after",
            )
        },
    )


def test_anonymous_subsets() -> None:
    for n in range(1, 9):
        row = inventory(n)
        assert row["copied_after"] <= row["copied_before"]
        assert all(w["selected_after"] <= w["selected_before"] for w in row["widths"])
        if n >= 6:
            assert row["copied_after"] < row["copied_before"]
            assert any(
                w["selected_after"] < w["selected_before"] for w in row["widths"]
            )


def test_projection_parity() -> None:
    result = compare()
    summary = result["aggregate"]
    assert result["all_subsets"]["subsets"] == 502
    assert (
        summary["same_plan"]
        == summary["same_projection"]
        == summary["same_citations"]
        == 15
    )
    assert summary["selected_after"] < summary["selected_before"]


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2, ensure_ascii=False, sort_keys=True))
