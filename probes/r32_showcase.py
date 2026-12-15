"""Produce a deterministic, static replay for internal reviewers, with synthetic data."""

import argparse
import json
from pathlib import Path
from typing import Any

from dbe.check_budget import CheckBudget
from dbe.context_demo import VARIANTS, fixture
from dbe.context_flow import run
from dbe.context_profiles import PROFILES
from dbe.context_types import Demo
from dbe.exam import freeze


def capture(d: Demo, budget: CheckBudget | None = None) -> dict[str, Any]:
    x = fixture(d)
    exam = freeze(x.task, budget=budget)
    row = exam.inspect()
    outcome = run(x, expected_exam=exam, budget=budget)
    r = outcome.internal
    if r.get("exam_id", exam.exam_id) != exam.exam_id:
        raise ValueError("decision differs from preflight")
    if r["status"] != "ready" and r["preview"]:
        raise ValueError("non-ready leak")
    if d.revoke_before_delivery and outcome.permit is not None:
        raise ValueError("late veto missed")
    papers = [
        dict(
            fields=p["fields"],
            bonus=p["bonus"],
            score=p["score"],
            eligible=p["eligible"],
            reason=p["reason"],
            selected=p["selected"],
            parts=p["breakdown"],
        )
        for p in r.get("papers", [])
    ]
    packets = [{k: v for k, v in z.items() if k != "id"} for z in r.get("packages", [])]
    proofs = (
        {}
        if outcome.permit is None
        else {k: outcome.permit.packet.fields[k].evidence for k in r["preview"]}
    )
    return dict(
        brief=x.task.brief or "合成确认条件　地点必需，其他七项均为偏好。",
        at=x.task.at[11:16],
        action=row["trigger"]["action"],
        reason=row["trigger"]["reason"],
        changed=row["trigger"]["changed"],
        phase=row["status"],
        status=r["status"],
        exam=exam.exam_id[:16],
        rubric=exam.rubric(),
        preview=r["preview"],
        evidence=proofs,
        papers=papers,
        packets=packets,
    )


def build() -> dict[str, Any]:
    samples = {}
    for scene in ("breakfast", "meeting", "ride", "fitness", "shopping"):
        spec = PROFILES[scene]
        rows = {}
        for variant in VARIANTS:
            for count in [1, 50]:
                for late in [False, True]:
                    d = Demo(
                        scene=scene,
                        variant=variant,
                        count=count,
                        revoke_before_delivery=late,
                    )
                    rows[f"{variant}-{count}-{int(late)}"] = capture(d)
                if (
                    rows[f"{variant}-{count}-0"]["exam"]
                    != rows[f"{variant}-{count}-1"]["exam"]
                ):
                    raise ValueError("late event leaked into exam")
        samples[scene] = dict(name=spec.title, labels=spec.labels, rows=rows)
    controlled = {}
    for count in (1, 50):
        d = Demo(
            variant="base",
            count=count,
            confirmed={
                k: "required" if k == "place" else "optional"
                for k in PROFILES["fitness"].labels
            },
        )
        for cap in (3, 5, 8):
            r = capture(d, CheckBudget(max_units=cap))
            if (
                len(r["papers"]) != count
                or len(r["preview"]) != cap
                or r["papers"][0]["score"] != 8 + cap
            ):
                raise ValueError("experimental control drift")
            controlled[f"{count}-{cap}"] = r
    return dict(scenes=samples, variants=VARIANTS, controlled=controlled)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    data = build()
    source = (
        Path(__file__).resolve().parents[1] / "web" / "r32_explorer.html"
    ).read_text()
    raw = json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=False,
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    with args.out.open("x", encoding="utf8") as f:
        f.write(source.replace("__R32_RECORDS__", raw))
    print("120 synthetic paths, 6 controlled examples, 0 external calls")


if __name__ == "__main__":
    main()
