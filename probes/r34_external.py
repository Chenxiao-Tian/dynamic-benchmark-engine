"""Offline compatibility probe for synthetic dynamic-merchant/0.3 fixtures only.

No fixture files are bundled. Never use the private scoring view as a packet.
In this protocol, "know" deliberately includes even out-of-scope or withdrawn
facts that are retained locally. They are never passed to the rule resolver.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from dbe import oracle, r34
from dbe.models import local_time
from dbe.r34_facts import snapshot

ROLES = {
    "guest": "owner",
    "navigation": "service",
    "airline": "service",
    "merchant": "merchant",
}


def normalize(view):
    if view["protocol"] != "dynamic-merchant/0.3":
        raise ValueError("unsupported protocol")
    m = view["merchant"]
    audience = f"guest/{m['id']}/reserve"
    rows = []
    for x in view["observations"]:
        policy = x["kind"] == "policy"
        if x["access"] != (["merchant"] if policy else ["guest"]):
            raise ValueError("unexpected test audience")
        r = {k: x[k] for k in oracle.OBS_KEYS}
        r.update(
            actor=ROLES[x["actor"]],
            access=[audience],
            kind="permission" if x["kind"] == "acl" else x["kind"],
        )
        rows.append(r)
    q = dict(
        merchant=m,
        principal="guest",
        recipient=m["id"],
        purpose="reserve",
        booking=view["booking"],
        profile="person.guest",
        profile_fields=list(m["fields"]),
        observations=rows,
        as_of=view["as_of"],
    )
    # The legacy input is a frozen synthetic catalog, without content receipts.
    # Reconstruct them here, exclusively for testing this older contract.
    q["consent_digests"] = {
        r["event_id"]: r34.consent_digest(q, r["text"].split()[1])
        for r in rows
        if r["kind"] == "consent" and r["entity"] == q["booking"]
    }
    return r34.Review.model_validate(q)


def answer(q):
    d = r34.prepare(q)
    facts = [r.model_dump() for r in q.observations if r.kind == "fact"]
    keys = sorted({k for row in facts for k in oracle._read(row["text"])[1]})
    private = snapshot(facts, q.as_of, q.booking, q.profile, q.audience, keys)
    know = {k: v["value"] for k, v in private.items() if v["state"] == "known"}
    return d, dict(
        need=d["need"],
        know=know,
        consented_version=d["consented_version"],
        auth=d["auth"],
        states=d["states"],
        deliver=d["eligible"],
        status=d["status"],
        evidence={k: [p["id"]] for k, p in d["proofs"].items()},
    )


def fixture(case, m, at):
    prefix = [
        o
        for o in case["observations"]
        if local_time(o["available_at"]) <= local_time(at)
    ]
    versions = {m["initial_version"]} | {
        o["text"].split()[1] for o in prefix if o["kind"] == "policy"
    }
    return dict(
        protocol="dynamic-merchant/0.3",
        booking=case.get("booking", "booking." + case["case_id"]),
        merchant=dict(
            id=m["id"],
            name=m["name"],
            fields=m["fields"],
            initial_version=m["initial_version"],
            versions={k: v for k, v in m["versions"].items() if k in versions},
        ),
        as_of=at,
        observations=prefix,
    )


def compare(q, plan, a, gold):
    need = a["need"]
    expected = gold["deliver"]
    auth = gold["auth"]
    ids = {r.id: r.event_id for r in q.observations}
    # Use the independently supplied witness, even at incomplete checkpoints.
    claims = {
        k: dict(status="known", value=v, evidence=[ids[i] for i in gold["evidence"][k]])
        for k, v in expected.items()
    }
    candidates = [dict(id="witness", **plan["scope"], fields=claims)] if claims else []
    actual = r34.evaluate(
        dict(
            task=q,
            expected_plan_id=plan["plan_id"],
            candidates=candidates,
            recheck_at=q.as_of,
        )
    )
    ready = gold["status"] == "ready"
    return dict(
        need=need["version"] == gold["need"]["version"]
        and all(
            set(need[k]) == set(gold["need"][k])
            for k in ("required", "optional", "forbidden", "fired_rules")
        ),
        know=gold["know"] == a["know"],
        auth=a["consented_version"] == gold["consented_version"]
        and all(a["auth"][k] == auth.get(k, auth["default"]) for k in gold["states"]),
        eligible=a["deliver"] == expected,
        states=a["status"] == gold["status"]
        and all(a["states"][k] == v for k, v in gold["states"].items()),
        proof=a["evidence"] == gold["evidence"],
        packet=actual["status"] == gold["status"]
        and actual["packet"] == (expected if ready else {}),
    )


def verify(folder):
    inputs = sorted(folder.glob("[A-Z]*.json"))
    if not inputs:
        raise ValueError("no timelines")
    passed = Counter()
    totals = Counter()
    errors = []
    for path in inputs:
        c = json.loads(path.read_bytes())
        merchant_path = (folder / c["merchant_file"]).resolve()
        if merchant_path.parent != folder.resolve() or merchant_path.suffix != ".json":
            raise ValueError("expected adjacent JSON definition")
        m = json.loads(merchant_path.read_bytes())
        for i, cp in enumerate(c["checkpoints"]):
            q = normalize(fixture(c, m, cp["as_of"]))
            d, a = answer(q)
            gold = cp["gold"]
            checks = compare(q, d, a, gold)
            passed.update({k: int(v) for k, v in checks.items()})
            missed = [k for k, v in checks.items() if not v]
            if missed:
                errors.append([c["case_id"], i + 1, missed])
            totals.update(
                checkpoints=1,
                ready=int(gold["status"] == "ready"),
                nonready=int(gold["status"] != "ready"),
                extra_fields=len(a["deliver"].keys() - gold["deliver"].keys()),
                missed_fields=len(gold["deliver"].keys() - a["deliver"].keys()),
                stale_or_wrong_values=sum(
                    gold["deliver"][k] != a["deliver"][k]
                    for k in a["deliver"].keys() & gold["deliver"].keys()
                ),
            )
            if (
                gold["consented_version"]
                and gold["consented_version"] != gold["need"]["version"]
            ):
                totals.update(
                    upgrade_window=1,
                    upgrade_ready=int(gold["status"] == "ready"),
                    upgrade_eligible_match=int(checks["eligible"]),
                    upgrade_packet_match=int(checks["packet"]),
                )
    return dict(
        timelines=len(inputs), totals=dict(totals), matches=dict(passed), errors=errors
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases", type=Path, help="local directory of synthetic test cases"
    )
    args = parser.parse_args()
    if args.cases:
        report = verify(args.cases)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if report["errors"]:
            raise SystemExit(1)
    else:
        _, result = answer(
            normalize(json.load(sys.stdin, object_pairs_hook=oracle._unique))
        )
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
