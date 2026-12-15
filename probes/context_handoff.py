"""Exercise the actual internal preview, including proof checks and minimization.

The field-coverage benchmark measures candidate contents. This stricter probe
measures what remains in the projected delivery. Never store answer values.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from random import Random
from statistics import mean
from typing import Any

from dbe.context import evaluate, prepare
from dbe.context_demo import fixture
from dbe.context_types import Demo, Preview, Task
from dbe.selection import package_key
from dbe.wire import digest
from probes.context_confirm import _labels
from probes.context_controls import context_pools

Row = dict[str, Any]


def run_brief(brief: str, count: int = 50) -> list[Row]:
    source = fixture(Demo()).model_dump()
    task = Task.model_validate(
        dict(
            source["task"],
            signal="task_start",
            brief=brief,
            previous_at=None,
            previous_brief=None,
            count=count,
        )
    )
    pin = prepare(task)["decision_id"]
    seed = next(c for c in source["candidates"] if len(c["fields"]) == 8)
    records = []
    for index, keys in enumerate(context_pools()):
        packets = [
            dict(seed, id=f"C{i:02}", fields={k: seed["fields"][k] for k in subset})
            for i, subset in enumerate(keys)
        ]
        request = Preview.model_validate(
            dict(
                task=task,
                candidates=packets,
                expected_plan_id=pin,
                recheck_at=source["recheck_at"],
            )
        )
        result = evaluate(request)
        chosen: list[str] = next(
            (c["fields"] for c in result["packages"] if c["selected"]), []
        )
        if result["status"] != "ready" and result["delivery"]:
            raise ValueError("unreleased delivery")
        if result["delivery"] and not set(result["delivery"]) <= set(chosen):
            raise ValueError("new fields were introduced")
        # Give direct ranking the same signals and the same downstream
        # projection. All benchmark packages already have valid proofs.
        direct: tuple[str, ...] = ()
        if result["status"] in {"ready", "abstain"} and result["selected"]:
            usable = [
                item for item in keys if not set(item).intersection(result["forbidden"])
            ]
            direct = min(usable, key=lambda fs: package_key(result, fs), default=())
        projected = sorted(
            set(direct).intersection(result["required"] + result["optional"])
        )
        threshold = (
            projected if direct and -package_key(result, direct)[0] >= 30 else []
        )
        records.append(
            dict(
                pool=index,
                status=result["status"],
                selected=result["selected"],
                package=chosen,
                direct=projected,
                threshold=threshold,
                delivery=list(result["delivery"]),
                plan_id=pin,
                decision_id=result["decision_id"],
            )
        )
    return records


def sensitivity(rows: list[Row], control: str) -> Row:
    """Illustrative field-based proxy only. Does not infer business feedback."""
    by_intent: dict[str, list[float]] = defaultdict(list)

    def u(row: Row, method: str) -> float:
        return 1.0 if row[method + "_complete"] else -1.0 if row[method] else -0.2

    for row in rows:
        by_intent[row["case"]].append(u(row, "delivery") - u(row, control))
    deltas = [mean(v) for v in by_intent.values()]
    rng = Random(1214)
    boot = sorted(mean(rng.choices(deltas, k=len(deltas))) for _ in range(10000))
    return dict(delta=mean(deltas), p025=boot[249], p975=boot[9749])


def run() -> Row:
    labels = _labels("confirm")
    raw = [run_brief(row["brief"]) for row in labels]
    rows = []
    for label, results in zip(labels, raw, strict=True):
        target = set(label["must"])
        for record in results:
            released = set(record["delivery"])
            completed = target <= released
            rows.append(
                dict(
                    case=label["id"],
                    **record,
                    package_complete=target <= set(record["package"]),
                    delivery_complete=completed,
                    direct_complete=target <= set(record["direct"]),
                    threshold_complete=target <= set(record["threshold"]),
                    optional_also=completed and label["extra"] in released,
                    outcome=("complete" if completed else "incomplete")
                    if released
                    else record["status"],
                )
            )
    return dict(
        scope="synthetic, non-dispatching preview; confirmation split, field coverage only",
        unique_briefs=len(labels),
        trials=len(rows),
        package_complete=sum(r["package_complete"] for r in rows),
        delivery_complete=sum(r["delivery_complete"] for r in rows),
        optional_also=sum(r["optional_also"] for r in rows),
        outcome=dict(Counter(r["outcome"] for r in rows)),
        controls={
            key: dict(
                complete=sum(r[key + "_complete"] for r in rows),
                empty=sum(not r[key] for r in rows),
                incomplete=sum(bool(r[key]) and not r[key + "_complete"] for r in rows),
            )
            for key in ("direct", "threshold")
        },
        proxy=dict(
            complete=1,
            incomplete=-1,
            no_output=-0.2,
            unit="brief",
            seed=1214,
            resamples=10000,
            comparison={k: sensitivity(rows, k) for k in ("direct", "threshold")},
        ),
        digest=digest(rows),
        records=rows,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    result = run()
    with args.out.open("x", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        fp.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()
