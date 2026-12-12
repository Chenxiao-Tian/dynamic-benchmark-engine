"""Public, development-only experiments. No experimental expectations in production paths."""

from __future__ import annotations

from itertools import chain
from secrets import token_bytes
from typing import Any

from .archive import Archive
from .engine import build, replay, run, sign
from .metrics import rate
from .oracle import packet
from .runtime import defects
from .scenarios import dinner
from .wire import digest

Row = dict[str, Any]


def normalize(answer: Row, ref: bool = False) -> list[str]:
    fields = answer["fields"]
    result = []
    for name in ("time", "location"):
        x = fields[name]
        result.extend([x["value"], (x["proofs"][0] if ref else x["evidence"])[0]])
    return result


def _trace(release: Row, report: Row) -> Row:
    b = release["bundle"]
    fixed = {t["at"][11:16]: t for t in b["tasks"] if t["channel"] == "fixed"}
    targets = [t for t in report["quality"]["flow"] if t["eligible"]]
    stages = {
        stage: list(chain.from_iterable(t[stage] for t in targets))
        for stage in ("generated", "validated", "published", "scored")
    }
    stages["dispatched"] = []
    stages["submitted"] = []
    verdicts = []
    for r in report["rows"]:
        if len(r["attempts"]) != 1:
            raise ValueError("E01 requires exactly one invocation")
        a = r["attempts"][0]
        if (
            a["status"] != "ok"
            or a["request_digest"] != r["request_digest"]
            or a["submission_digest"] != digest(r["answer"])
        ):
            raise ValueError("unverified submission")
        if r["channel"] == "dynamic":
            if a["calls"] == 1:
                stages["dispatched"].append(r["item"])
            if r["answer"] is not None:
                stages["submitted"].append(r["item"])
        verdicts.append(
            dict(
                item=r["item"],
                invocation=a["invocation"],
                slot=r["at"][11:16],
                reference=normalize(r["reference"], True),
                answer=normalize(r["answer"]),
                release_digest=release["digest"],
                request_digest=r["request_digest"],
                submission_digest=r["submission_digest"],
                **{"pass": r["verdict"]["passed"]},
            )
        )
    return dict(
        run=report["id"],
        stream_digest=digest(b["scenario"]["observations"]),
        release_digest=release["digest"],
        fixed_ids={k: t["id"] for k, t in fixed.items()},
        fixed_refs={k: normalize(t["reference"], True) for k, t in fixed.items()},
        eligible=len(targets),
        loss=next((t["reason"] for t in targets if t["reason"]), None),
        target_stages=stages,
        verdicts=verdicts,
    )


def four_arms(name: str, key: bytes) -> tuple[Row, list[Row]]:
    trace: Row = {"profile": "e01-v2", "arms": {}}
    artifacts = []
    for arm in "ABCD":
        s = dinner(arm)
        cut = (
            [o["id"] for o in s["observations"] if o["observed_at"][11:16] == "09:22"]
            if arm == "D"
            else []
        )
        b = build(s, cut=cut)
        release = sign(b, key)
        report = run(release, name, key)
        replay(report, release, key)
        trace["arms"][arm] = _trace(release, report)
        artifacts.append(dict(arm=arm, release=release, report=report))
    return trace, artifacts


def _transient(key: bytes) -> Row:
    s = dinner(transient=True)
    fixed = sign(build(s, "fixed"), key)
    dynamic = sign(build(s), key)
    base = run(fixed, "miss_partial", key)
    mutant = run(dynamic, "miss_partial", key)
    good = run(dynamic, "rule", key)
    intermediate = [
        r
        for r in mutant["rows"]
        if r["channel"] == "dynamic" and r["at"][11:16] == "09:23"
    ]
    if len(intermediate) != 1:
        raise ValueError("no unique short-window dispatch")
    probe = intermediate[0]
    restored = next(r for r in good["rows"] if r["at"][11:16] == "09:25")

    def prefix(b: Row) -> list[str]:
        return [
            digest(packet(b["scenario"], t))
            for t in b["tasks"]
            if t["at"] <= probe["at"]
        ]

    unchanged = prefix(dynamic["bundle"]) == prefix(build(dinner()))
    missed = any(
        g["reason"] == "missed_window" and g["at"][11:16] == "09:22"
        for g in build(s, delay=180)["quality"]["gaps"]
    )
    expected = normalize(probe["reference"], True)[2:]
    actual = normalize(probe["answer"])[2:]
    passed = (
        base["metrics"]["total"] == base["metrics"]["passed"] == 6
        and good["metrics"]["strict"] == 1
        and not probe["verdict"]["passed"]
        and expected == ["C", "e3"]
        and actual == ["B", "e2"]
        and normalize(restored["reference"], True)[2:] == ["B", "e4"]
        and unchanged
        and missed
    )
    return dict(
        passed=passed,
        fixed_passed=base["metrics"]["passed"],
        fixed_total=base["metrics"]["total"],
        dynamic_passed=mutant["metrics"]["passed"],
        dynamic_total=mutant["metrics"]["total"],
        at=probe["at"],
        expected=expected[0],
        actual=actual[0],
        expected_proof=expected[1],
        actual_proof=actual[1],
        restored=normalize(restored["reference"], True),
        prefix_equal=unchanged,
        late_dispatch_missed=missed,
        failure_reasons=probe["verdict"]["reasons"],
    )


def acceptance(
    name: str = "rule", *, key: bytes | None = None, archive: Row | None = None
) -> Row:
    from probes.check_e01 import check

    key = key or token_bytes(32)
    trace, artifacts = four_arms(name, key)
    # Structural checks here use examiner logs. CLI verifies the service's own append log separately.
    records = [
        dict(
            run=a["run"],
            item=r["item"],
            invocation=r["invocation"],
            request_digest=r["request_digest"],
            submission_digest=r["submission_digest"],
        )
        for a in trace["arms"].values()
        for r in a["verdicts"]
    ]
    linked = check(trace, records)
    if archive is not None:
        archive.update(trace=trace, artifacts=artifacts)
    results = []
    for arm, a in trace["arms"].items():
        t = a["target_stages"]
        results.append(
            dict(
                arm=arm,
                targets=a["eligible"],
                generated=len(t["generated"]),
                validated=len(t["validated"]),
                published=len(t["published"]),
                executed=len(t["dispatched"]),
                scored=len(t["scored"]),
                coverage=rate(len(t["published"]), a["eligible"]),
                later=[a["fixed_refs"][k][2] for k in ("09:25", "09:30", "09:35")],
                calls=len(a["verdicts"]),
                loss=a["loss"],
                passed=True,
            )
        )
    transient = _transient(key)
    return dict(
        passed=linked == 25 and transient["passed"],
        arms=results,
        transient=transient,
        linked=linked,
        adapter=name,
        receipt_source="examiner",
        synthetic=True,
    )


def study_arm(
    s: Row, strategy: str, quota: int = 6, sink: Archive | None = None
) -> Row:
    key = token_bytes(32)
    b = build(s, strategy, quota=quota)
    release = sign(b, key)
    base = run(release, "rule", key)
    if sink:
        sink.append(release, base)
    hits: Row = {}
    control = base["rows"]
    spent = {
        k: base["metrics"][k]
        for k in (
            "calls",
            "tokens",
            "cost",
            "elapsed_ms",
            "input_bytes",
            "output_bytes",
        )
    }
    errors = base["metrics"]["failures"]
    for mutation in defects():
        faulty = run(release, mutation, key)
        if sink:
            sink.append(release, faulty)
        for k in spent:
            spent[k] += faulty["metrics"][k]
        errors += faulty["metrics"]["failures"]
        for a, z in zip(control, faulty["rows"], strict=True):
            if a["item"] != z["item"] or a["request_digest"] != z["request_digest"]:
                raise ValueError("unmatched mutation")
            if (
                a["verdict"]["passed"]
                and not z["verdict"]["passed"]
                and z["answer"] is not None
                and z["answer"] != a["answer"]
                and not any(x["error"] for x in z["attempts"])
            ):
                hits[mutation] = dict(
                    item=z["item"],
                    at=z["at"],
                    request_digest=z["request_digest"],
                    correct=a["answer"],
                    faulty=z["answer"],
                    reasons=z["verdict"]["reasons"],
                )
                break
    return dict(
        strategy=strategy,
        tasks=len(control),
        defects=sorted(hits),
        missed=sorted(set(defects()) - hits.keys()),
        witnesses=hits,
        quota=quota,
        errors=errors,
        control_failures=len(control) - base["metrics"]["passed"],
        false_rejections=sum(
            not t["validation"]["checks"]["accept_correct"] for t in b["tasks"]
        ),
        coverage=base["quality"]["coverage"],
        **spent,
    )


def compare(s: Row, sink: Archive | None = None) -> Row:
    arms = [
        study_arm(s, mode, sink=sink)
        for mode in ("static", "fixed", "dynamic", "coverage")
    ]
    static, fixed, dynamic, _ = [set(a["defects"]) for a in arms]
    return dict(
        strategies=arms,
        both=sorted(static & dynamic),
        static_only=sorted(static - dynamic),
        dynamic_only=sorted(dynamic - static),
        neither=sorted(set(defects()) - (dynamic | static)),
        dynamic_over_fixed=sorted(dynamic - fixed),
        fixed_over_dynamic=sorted(fixed - dynamic),
        synthetic=True,
    )
