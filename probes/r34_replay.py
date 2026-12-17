"""Replay hand-labelled stories and exercise the real candidate interface."""

import argparse
import json
from collections import Counter
from pathlib import Path

from dbe import r34
from probes.r34_examples import cases


def task_for(case, step):
    q = dict(
        principal="guest",
        recipient=case["id"],
        purpose="reserve",
        booking=case["booking"],
        profile="person.guest" if case["id"] == "studio" else None,
        profile_fields=["aid"] if case["id"] == "studio" else [],
        merchant=case["merchant"],
        observations=[
            o for o in case["observations"] if o["available_at"] <= step["at"]
        ],
        as_of=step["at"],
    )

    q["consent_digests"] = {
        o["event_id"]: r34.consent_digest(q, o["text"].split()[1])
        for o in q["observations"]
        if o["kind"] == "consent"
    }
    return q


def proposed(q, values, name="full"):
    # Fixtures use unique (field,value) pairs. These are acceptance witnesses
    # built from handwritten expectations, never the evaluator's answer.
    claims = {}
    for k, v in values.items():
        proof = next(
            o["event_id"]
            for o in q["observations"]
            if o["kind"] == "fact" and o["text"].split(" ", 1)[1] == f"{k}={v}"
        )
        claims[k] = dict(status="known", value=v, evidence=[proof])
    return dict(
        id=name,
        principal=q["principal"],
        recipient=q["recipient"],
        purpose=q["purpose"],
        entity=q["booking"],
        fields=claims,
    )


def replay():
    stories = []
    results = Counter()
    for case in cases():
        prev = None
        steps = []
        for step in case["steps"]:
            q = task_for(case, step)
            d = r34.prepare(q)
            target = step["eligible"]
            names = q["merchant"]["fields"]
            candidates = [proposed(q, target)] if target else []
            result = r34.evaluate(
                dict(
                    task=q,
                    expected_plan_id=d["plan_id"],
                    candidates=candidates,
                    recheck_at=q["as_of"],
                )
            )
            if (
                d["status"] != step["status"]
                or d["eligible"] != target
                or result["status"] != step["status"]
                or result["packet"] != (target if step["status"] == "ready" else {})
            ):
                raise AssertionError(
                    (case["id"], step["at"], d["status"], result["status"])
                )
            results[d["status"]] += 1
            version = d["need"]["version"]
            fired = d["need"]["fired_rules"]
            labels = {"form": "订单表单", "profile": "个人档案", "scale": "称重记录"}
            fields = [
                dict(
                    key=k,
                    label=meta["label"],
                    tier=meta["tier"],
                    need=d["roles"][k],
                    state=d["states"][k],
                    change=d["changes"][k],
                    value=d["eligible"].get(k),
                    source=labels.get(d["proofs"].get(k, {}).get("source")),
                )
                for k, meta in names.items()
            ]
            steps.append(
                dict(
                    at=q["as_of"],
                    event=step["event"],
                    version=version,
                    consented=d["consented_version"],
                    status=d["status"],
                    trigger=r34.trigger(prev, d),
                    fields=fields,
                    eligible=d["eligible"],
                    packet=result["packet"],
                    rules=[
                        r["why"]
                        for r in q["merchant"]["versions"][version]["rules"]
                        if r["id"] in fired
                    ],
                )
            )
            prev = d
        stories.append(
            {k: case[k] for k in ("id", "title", "summary")} | {"steps": steps}
        )
    return {
        "protocol": r34.VERSION,
        "checked": results.total(),
        "statuses": dict(results),
        "cases": stories,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    out = replay()
    data = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(data + "\n", encoding="utf-8")
        print(out["checked"], "checkpoints", out["statuses"])
    else:
        print(data)


if __name__ == "__main__":
    main()
