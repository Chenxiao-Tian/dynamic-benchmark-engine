"""Only paired, post-decision statistics. One observation is one ordered pool."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from random import Random
from typing import Any

Row = dict[str, Any]
SEED = 73114
REPS = 2000


def threshold(scores: list[int | None], target: int) -> int:
    """Development only. Keep unavailable decisions in the denominator."""

    def distance(t: int) -> tuple[int, int]:
        count = sum(s is not None and s >= t for s in scores)
        return abs(count - target), -t

    return min(range(82), key=distance)


def inspect_papers(generated: list, eligible: list, selected: list, needed: set) -> Row:
    return dict(
        generated_count=len(generated),
        eligible_count=len(eligible),
        generated_exact=any(set(p) == needed for p in generated),
        eligible_exact=any(set(p) == needed for p in eligible),
        selected_exact=bool(selected) and set(selected) == needed,
        extra_hard=bool(set(selected) - needed),
        missing_hard=bool(selected) and bool(needed - set(selected)),
    )


def papers_summary(items: list[Row]) -> Row:
    n = len(items)
    counts = {
        k: sum(r[k] for r in items)
        for k in (
            "generated_exact",
            "eligible_exact",
            "selected_exact",
            "extra_hard",
            "missing_hard",
        )
    }

    def dist(key: str) -> Row:
        return dict(
            zero=sum(r[key] == 0 for r in items),
            one=sum(r[key] == 1 for r in items),
            many=sum(r[key] > 1 for r in items),
        )

    def ratio(num: int, den: int) -> float | None:
        return num / den if den else None

    return dict(
        tasks=n,
        generated=dist("generated_count"),
        eligible=dist("eligible_count"),
        **counts,
        natural_exact_rate=ratio(counts["generated_exact"], n),
        pick_given_generated=ratio(
            sum(r["selected_exact"] and r["generated_exact"] for r in items),
            counts["generated_exact"],
        ),
        pick_given_eligible=ratio(
            sum(r["selected_exact"] and r["eligible_exact"] for r in items),
            counts["eligible_exact"],
        ),
    )


def compare(pairs: Iterable[tuple[Row, Row]]) -> Row:
    """Check joint outputs only. A value/proof delta requires a shared field."""
    counts = dict.fromkeys(
        (
            "both",
            "trial_only",
            "control_only",
            "neither",
            "fields_differ",
            "values_differ",
            "evidence_differ",
        ),
        0,
    )
    for a, b in pairs:
        if a and b:
            counts["both"] += 1
            counts["fields_differ"] += int(a.keys() != b.keys())
            shared = a.keys() & b.keys()
            counts["values_differ"] += int(any(a[k][0] != b[k][0] for k in shared))
            counts["evidence_differ"] += int(
                any(sorted(a[k][1]) != sorted(b[k][1]) for k in shared)
            )
        else:
            counts["trial_only" if a else "control_only" if b else "neither"] += 1
    return counts


def paired(rows: list[Row], trial: str, control: str) -> Row:
    """Balanced cluster design, paired strata. Keep the entire user history."""
    groups: dict[str, dict[str, list[Row]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        groups[r["scene"]][r["group"]].append(r)
    result = compare((r[trial]["output"], r[control]["output"]) for r in rows)
    rng = Random(SEED)
    metrics: tuple[str, ...] = ("complete", "incorrect", "utility")
    if "violation" in rows[0][trial]:
        metrics += (
            "missing",
            "abstain",
            "clarify",
            "forbidden",
            "violation",
            "no_output",
            "fields_complete",
        )
    for key in metrics:
        strata = []
        for members in groups.values():
            strata.append(
                [
                    sum(r[trial][key] - r[control][key] for r in obs) / len(obs)
                    for obs in members.values()
                ]
            )

        def draw(resample: bool, strata: list = strata) -> float:
            return sum(
                sum(rng.choices(xs, k=len(xs)) if resample else xs) / len(xs)
                for xs in strata
            ) / len(strata)

        estimate = draw(False)
        if key not in ("complete", "incorrect", "utility") and all(
            min(xs) == max(xs) for xs in strata
        ):
            boot = [estimate] * REPS
        else:
            boot = sorted(draw(True) for i in range(REPS))
        result[key] = dict(
            delta=round(estimate, 6), p025=round(boot[49], 6), p975=round(boot[1949], 6)
        )
    return result


def outcome(output: Row, complete: bool, status: str) -> Row:
    if complete and not output:
        raise ValueError("empty projection cannot be complete")
    return dict(
        output=output,
        complete=complete,
        incorrect=bool(output) and not complete,
        utility=1 if complete else -1 if output else -0.2,
        status=status,
        abstain=status == "abstain",
        clarify=status == "clarify",
        no_output=not output,
    )


def totals(items: list[Row]) -> Row:
    n = len(items)
    return dict(
        n=n,
        complete=sum(r["complete"] for r in items),
        incorrect=sum(r["incorrect"] for r in items),
        no_output=sum(not r["output"] for r in items),
        status=dict(Counter(r["status"] for r in items)),
        proxy=round(sum(r["utility"] for r in items) / n, 6),
    )
