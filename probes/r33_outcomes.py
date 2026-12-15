"""Synthetic outcome collection and loss-of-followup controls. No network."""

import argparse
import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from dbe.outcomes33 import ARMS, Assignment, Observation33, Registry, audit
from dbe.wire import digest


def blank() -> Registry:
    rows = []
    for i in range(6):
        for arm in ARMS:
            rows.append(
                Assignment(
                    tenant=digest("demo"),
                    scene="fitness",
                    subject=digest([arm, i // 2]),
                    event=digest([arm, i]),
                    arm=arm,
                    policy=digest([arm, "frozen"]),
                    at=f"2026-12-15T15:0{i}:00+08:00",
                )
            )
    return Registry(
        study=digest("exercise"),
        mode="synthetic_only",
        closes="2026-12-16T15:00:00+08:00",
        assignments=rows,
    )


def fixtures(plan: Registry) -> list[Observation33]:
    anchor = plan.anchor()
    return [
        Observation33(
            registration=anchor,
            assignment=digest(x.model_dump()),
            receipt=digest(["receipt", x.event]),
            recorded="2026-12-15T15:30:00+08:00",
            disposition="completed",
            success=i // 3 < 4,
            incident=False,
            cost_micros=200,
            elapsed_ms=40,
            corrections=0,
        )
        for i, x in enumerate(plan.assignments)
    ]


def demo() -> dict[str, Any]:
    p = blank()
    a = p.anchor()
    obs = fixtures(p)
    return dict(
        synthetic_only=True,
        business_feedback_available=False,
        registry=p.model_dump(),
        receipts=[v.model_dump() for v in obs],
        unobserved=audit(p, a, []),
        complete_example=audit(p, a, obs + [obs[0]]),
        selective_loss=audit(
            p,
            a,
            [r for i, r in enumerate(obs) if not (i % 3 == 2 and r.success is False)],
        ),
        incident=audit(p, a, [obs[0].model_copy(update={"incident": True}), *obs[1:]]),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", type=Path)
    ap.add_argument("--anchor")
    ap.add_argument("--receipts", type=Path)
    a = ap.parse_args()
    if a.plan and a.anchor and a.receipts:
        result = audit(
            Registry.model_validate_json(a.plan.read_bytes()),
            a.anchor,
            TypeAdapter(list[Observation33]).validate_json(a.receipts.read_bytes()),
        )
    elif a.plan or a.anchor or a.receipts:
        ap.error("all three inputs required")
    else:
        result = demo()
    print(json.dumps(result, indent=2, ensure_ascii=False))
