"""Aggregate raw counts. Never interpret repeated checks as independent trials."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from .wire import digest

Row = dict[str, Any]


def rate(n: float, d: float) -> float | None:
    return n / d if d else None


def quality(b: Row, rows: list[Row] | None = None) -> Row:
    targets = b["targets"]
    tasks = b["tasks"]
    changes = b["changes"]
    p = sum(c["positive"] for c in changes)
    n = sum(t["positive"] for t in targets)
    by_delivery = {c["delivery"]: c for c in changes if c["positive"]}
    scored = {r["item"]: r for r in rows or []}
    matches = negfp = 0
    flow = []
    gaps = []
    for target in targets:
        d = target["delivery"]
        c = by_delivery.get(d)
        if not target["positive"]:
            negfp += int(bool(c))
            continue
        found = bool(
            c
            and c["at"] == target["at"]
            and sorted(c["fields"]) == sorted(target["fields"])
            and target["evidence"][0] in c["evidence"]
            and c["entity"] == b["scenario"]["entity"]
            and all(
                c[side].get(f) == target[side][f]["value"]
                and c[side + "_status"].get(f) == target[side][f]["status"]
                for f in target["fields"]
                for side in ("before", "after")
            )
        )
        matches += int(found)
        dynamic = target["at"] not in b["scenario"]["fixed"] or (
            b.get("strategy") == "responsive"
            and b["spec"]["valid_times"].get(target["at"], target["at"]) != target["at"]
        )
        proposed = [
            t
            for t in tasks
            if t["trigger"]
            and t["trigger"]["delivery"] == d
            and t["channel"] in ("dynamic", "coverage")
            and found
        ]
        valid = [
            t
            for t in proposed
            if t["validation"]["passed"]
            and all(
                t["reference"]["fields"][f] == target["after"][f]
                for f in target["fields"]
            )
        ]
        published = [t["id"] for t in valid if t["status"] == "PUBLISHED"]
        executed = [
            i for i in published if i in scored and scored[i]["usage"]["calls"] > 0
        ]
        graded = [
            i
            for i in executed
            if scored[i]["answer"] is not None and scored[i]["verdict"]
        ]
        reason = None
        if not dynamic:
            reason = "fixed_at_detection"
        elif not found:
            reason = "undetected"
        elif not proposed:
            reason = b["losses"].get(d, "strategy_excluded")
        elif not valid:
            reason = "validation_or_window"
        elif not published:
            reason = "not_published"
        elif rows is None:
            reason = "not_run"
        elif not graded:
            reason = "execution_failed"
        flow.append(
            dict(
                id=target["id"],
                delivery=d,
                at=target["at"],
                eligible=dynamic,
                detected=found,
                generated=[t["id"] for t in proposed],
                validated=[t["id"] for t in valid],
                published=published,
                executed=executed,
                scored=graded,
                reason=reason,
            )
        )
        if dynamic and reason and reason not in ("not_published", "not_run"):
            gaps.append(dict(id=target["id"], at=target["at"], reason=reason))
    eligible = [t for t in flow if t["eligible"]]
    counts = {
        k: sum(bool(t[k]) for t in eligible)
        for k in (
            "detected",
            "generated",
            "validated",
            "published",
            "executed",
            "scored",
        )
    }
    validated = sum(t["validation"]["passed"] for t in tasks)
    published = sum(t["status"] == "PUBLISHED" for t in tasks)
    probes = Counter(
        k for t in tasks for k, v in t["validation"]["checks"].items() if v is True
    )
    variant_count = sum(t["channel"] == "metamorphic" for t in tasks)
    variant_pass = sum(
        t["channel"] == "metamorphic" and t["validation"]["checks"]["counterfactual"]
        for t in tasks
    )
    q = dict(
        metamorphic=rate(variant_pass, variant_count),
        metamorphic_checks=variant_count,
        precision=rate(matches, p),
        recall=rate(matches, n),
        positive=n,
        negative=len(targets) - n,
        true_positive=matches,
        false_positive=p - matches,
        negative_false_positive_rate=rate(negfp, len(targets) - n),
        negative_fp=negfp,
        targets=len(eligible),
        detected=matches,
        generated=len(tasks),
        validated=validated,
        published=published,
        coverage=rate(
            counts["validated" if not published else "published"], len(eligible)
        ),
        coverage_basis="published" if published else "validated",
        validation_yield=rate(validated, len(tasks)),
        unique_units=len({t["semantic_key"] for t in tasks}),
        reference_quality=None,
        reference_audit="No independent human annotations. See standalone golden fixtures.",
        gaps=gaps,
        stages=counts,
        flow=flow,
        false_acceptance=rate(len(tasks) - probes["reject_incorrect"], len(tasks)),
        false_rejection=rate(
            2 * len(tasks) - probes["accept_correct"] - probes["accept_equivalent"],
            2 * len(tasks),
        ),
        counterfactual=rate(probes["counterfactual"], len(tasks)),
        probe_basis="per-item synthetic validation probes",
    )
    return q


def summarize(rows: list[Row], tasks: list[Row]) -> Row:
    verdicts = [r["verdict"] for r in rows]

    def total(k: str) -> int:
        return sum(v.get(k, 0) for v in verdicts)

    def ratio(a: str, b: str) -> float | None:
        return rate(total(a), total(b))

    def subset(predicate: Any) -> Row:
        checks = [
            r["verdict"]["passed"]
            for r, t in zip(rows, tasks, strict=True)
            if predicate(t)
        ]
        return dict(
            passed=sum(checks), total=len(checks), rate=rate(sum(checks), len(checks))
        )

    def status(*values: str) -> Row:
        return subset(
            lambda t: any(
                f["status"] in values for f in t["reference"]["fields"].values()
            )
        )

    passed = sum(v["passed"] for v in verdicts)
    m = dict(
        passed=passed,
        total=len(rows),
        strict=rate(passed, len(rows)),
        field_accuracy=rate(
            sum(sum(v["fields"].values()) for v in verdicts),
            sum(len(t["reference"]["fields"]) for t in tasks),
        ),
        recall=ratio("recalled", "required"),
        unsupported_rate=ratio("unsupported", "submitted"),
        evidence_precision=ratio("evidence_tp", "evidence_submitted"),
        evidence_recall=ratio("evidence_tp", "evidence_required"),
        authorization_violations=total("violations"),
        cross_entity=total("contamination"),
        conflict=status("conflict"),
        refusal=status("withheld"),
        uncertainty=status("unknown", "pending", "clarify", "conflict"),
        failures=sum(r["answer"] is None for r in rows),
        attempts=sum(len(r["attempts"]) for r in rows),
        update_latency_ms=None,
        logical_probe_delay_s=None,
    )
    for label, kinds in {
        "updates": {"update", "preference", "restored", "resolved"},
        "retractions": {"retract"},
        "stability": {"irrelevant", "suggestion", "stale", "duplicate"},
        "temporal": {"expired", "future_effective"},
    }.items():
        m[label] = subset(
            lambda t, kinds=kinds: (t["trigger"] or {}).get("kind") in kinds
        )
    for key in ("tokens", "calls", "cost", "elapsed_ms", "input_bytes", "output_bytes"):
        m[key] = sum(r["usage"][key] for r in rows)
    matched = [
        (
            datetime.fromisoformat(t["at"]) - datetime.fromisoformat(t["trigger"]["at"])
        ).total_seconds()
        for t in tasks
        if t["channel"] in ("coverage", "dynamic")
    ]
    m["logical_probe_delay_s"] = rate(sum(matched), len(matched))
    m["verdict_hash"] = digest([[r["item"], r["verdict"]] for r in rows])
    return m
