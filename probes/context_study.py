"""Paired, offline context-selection audit on clean synthetic fitness packages.

From a clean checkout run `python -m probes.context_study --out <fresh directory>`.
Use the printed policy fingerprint with `--expect-policy SHA --split blind` to
check the same policy before opening a separately authored synthetic split.
The unit of resampling is the brief, never individual pools. A successful
selection covers every annotated requirement. Refusing to choose is counted
as unsuccessful. The oracle never provides information to the decision paths.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from random import Random
from typing import Any

from dbe.wire import digest
from probes.context_controls import (
    FIELDS,
    GOAL,
    HISTORY,
    LEGACY_ARMS,
    N_POOLS,
    Fields,
    Legacy,
    context_pools,
)

ROOT = Path(__file__).resolve().parents[1]
Row = dict[str, Any]
# Score at the matched delivery boundary on the known development split.
# Freeze before testing transfer. No subsequent choice sees test outcomes.
DIRECT_THRESHOLD = 30
ARMS = (*LEGACY_ARMS, "direct", "direct_threshold", "single", "selected")
# Canonical rows [id, pool_index, fixed, direct, selected, rerank, top3] from the
# frozen picks.csv. D00 is a demonstration and is never part of this replay.
LEGACY_WITNESS = "a8bad2ae893f2630a53b397ccdacb6ab0b5806eacf01268be7027e8770f3839c"
FIXTURE_SHA = {
    "blind": "527f0d1b4df17cd03c36b5e3565f1996face8b4f96363d5d16a0757fde3f2e49",
    "development": "a6c365f2299a5b9c3e09516d29842c75453e200074690e7df24f8eb8b0bf90eb",
}
POOL_SHA = "ba797426b07dddc4a0859e0df02fd2bd9b4c2dc890cf65ca3cb96f4110e1fa94"
RESAMPLES = 10000


def source_hashes() -> dict[str, str]:
    """Make comparisons across different parser and policy revisions explicit."""
    return {
        name: sha256((ROOT / name).read_bytes()).hexdigest()
        for name in (
            "dbe/intent.py",
            "dbe/selection.py",
            "probes/context_controls.py",
            "probes/context_study.py",
        )
    }


def load_labels(split: str) -> list[Row]:
    if split not in FIXTURE_SHA:
        raise ValueError("unknown or not yet frozen fixture")
    data = (ROOT / "checks" / "fixtures" / f"context_{split}.json").read_bytes()
    if sha256(data).hexdigest() != FIXTURE_SHA[split]:
        raise ValueError(f"fixture changed: {split}")
    labels: list[Row] = json.loads(data)
    if not labels or len({row["id"] for row in labels}) != len(labels):
        raise ValueError("empty or repeated intent id")
    for row in labels:
        if not (
            row["brief"].strip()
            and row["goal"] in GOAL
            and len(row["must"]) == len(set(row["must"])) == 3
            and row["extra"] not in row["must"]
            and set([*row["must"], row["extra"]]) <= set(FIELDS)
        ):
            raise ValueError(f"invalid intent label: {row['id']}")
    return labels


def decide(brief: str, goal: str, pools: list[list[Fields]]) -> Row:
    """Only observable inputs cross this boundary. Each arm sees identical pools."""
    from dbe.selection import choose_fields, plan_fitness

    old = Legacy.plan(brief, goal)
    plan = plan_fitness(brief, goal, 50)
    single = plan_fitness(brief, goal, 1)
    perturbed = plan_fitness(HISTORY + brief, goal, 50)
    picks = []
    for pool in pools:
        decisions = old.pick(pool)
        decisions.update(
            direct=choose_fields(plan, list(pool), direct=True),
            selected=choose_fields(plan, list(pool)),
            single=choose_fields(single, list(pool)),
        )
        direct = decisions["direct"]
        score = sum(plan["weights"][f] for f in (direct or ()))
        decisions["direct_threshold"] = direct if score >= DIRECT_THRESHOLD else None
        if any(
            choice is not None and choice not in pool for choice in decisions.values()
        ):
            raise ValueError("choice outside the supplied candidate pool")
        picks.append(decisions)

    return dict(
        status=plan["status"],
        required=plan["required"],
        weights=plan["weights"],
        optional=plan["optional"],
        forbidden=plan["forbidden"],
        paper=plan["selected"],
        paper_count=len(plan["papers"]),
        papers_digest=digest(plan["papers"]),
        one_paper=single["selected"],
        history_paper=perturbed["selected"],
        old_paper=old.paper,
        old_history_paper=Legacy.plan(HISTORY + brief, goal).paper,
        picks=picks,
    )


def _diagnose(decision: Row, good: list[Fields], pick: Fields | None) -> str:
    if pick in good:
        return "success"
    if not good:
        return "no_complete_candidate"
    if decision["status"] != "ready":
        return "clarification"
    if not any(set(decision["paper"]).issubset(c) for c in good):
        return "paper_excludes_all_complete"
    if not pick:
        return "abstained_despite_paper_match"
    return "selected_incomplete_despite_paper_match"


def evaluate(row: Row, decision: Row, pools: list[list[Fields]]) -> Row:
    """Attach independent task feedback after the two selection rounds."""
    must = set(row["must"])
    preferred = must | {row["extra"]}
    paper = set(decision["paper"])
    choices = []
    for j, (pool, picks) in enumerate(zip(pools, decision["picks"], strict=True)):
        good = [c for c in pool if must.issubset(c)]
        choices.append(
            dict(
                pool=j,
                direct_score=sum(
                    decision["weights"][f] for f in (picks["direct"] or ())
                ),
                full_candidates=len(good),
                preference_available=any(preferred.issubset(c) for c in good),
                selected_diagnosis=_diagnose(decision, good, picks["selected"]),
                picks={
                    arm: pool.index(c) if c is not None else None
                    for arm, c in picks.items()
                },
                success=[k for k in ARMS if picks[k] in good],
                preference=[k for k in ARMS if preferred.issubset(picks[k] or ())],
            )
        )
    return dict(
        id=row["id"],
        brief=row["brief"],
        goal=row["goal"],
        must=row["must"],
        extra=row["extra"],
        decision={key: value for key, value in decision.items() if key != "picks"},
        missing=sorted(must - paper),
        excess=sorted(paper - must),
        trials=choices,
    )


def _paired(diffs: list[int]) -> Row:
    """Original paired 95% percentile sensitivity interval with seed 1214."""
    n = len(diffs)
    rng = Random(1214)
    draws = sorted(sum(rng.choices(diffs, k=n)) for _ in range(RESAMPLES))
    pairs = n * N_POOLS
    return dict(
        delta=sum(diffs) / pairs,
        p025=draws[RESAMPLES // 40 - 1] / pairs,
        p975=draws[-RESAMPLES // 40 - 1] / pairs,
        intent_wins=sum(d > 0 for d in diffs),
        intent_losses=sum(d < 0 for d in diffs),
        intent_ties=diffs.count(0),
    )


def _totals(trials: list[Row], arm: str) -> Row:
    n = len(trials)
    complete = sum(arm in trial["success"] for trial in trials)
    refused = sum(trial["picks"][arm] is None for trial in trials)
    incomplete = n - complete - refused
    # Explicit synthetic loss scenarios. No implicit value for speed or preference.
    return dict(
        success=complete,
        rate=complete / n,
        incorrect=incomplete,
        abstain=refused,
        deliveries=n - refused,
        error_if_delivered=(incomplete / (n - refused) if refused < n else None),
        with_preference=sum(arm in trial["preference"] for trial in trials),
        success_if_delivered=(complete / (n - refused) if refused < n else None),
        utility_per_trial=[
            dict(
                incomplete_cost=loss,
                refusal_cost=cost,
                value=(complete - incomplete * loss - refused * cost) / n,
            )
            for loss in (1, 5)
            for cost in (0, 0.2)
        ],
    )


def _matched_direct(trials: list[Row]) -> Row:
    """Match aggregate delivery count by keeping the highest direct scores.

    Only non-null decisions compete. Uniform randomization at a tied score
    yields a fractional expectation. This is a diagnostic comparison; a
    production threshold must be calibrated on a different dataset.
    """
    target = sum(t["picks"]["selected"] is not None for t in trials)
    bins: dict[int, list[Row]] = defaultdict(list)
    for t in trials:
        if t["picks"]["direct"] is not None:
            bins[t["direct_score"]].append(t)
    left = target
    complete = 0.0
    boundary = None
    for score in sorted(bins, reverse=True):
        if left == 0:
            break
        group = bins[score]
        take = min(len(group), left)
        complete += take * sum("direct" in t["success"] for t in group) / len(group)
        boundary = dict(score=score, accepted=take, tied=len(group))
        left -= take
    if left:
        raise ValueError("cannot match delivery counts")
    return dict(
        deliveries=target,
        abstain=len(trials) - target,
        boundary=boundary,
        expected_success=complete,
        expected_incorrect=target - complete,
        error_if_delivered=(target - complete) / target if target else None,
    )


def _compare(trials: list[Row], rows: list[Row], arm: str, methods: Row) -> Row:
    diffs = [
        sum(
            int("selected" in t["success"]) - int(arm in t["success"])
            for t in r["trials"]
        )
        for r in rows
    ]
    both = [
        t
        for t in trials
        if t["picks"]["selected"] is not None and t["picks"][arm] is not None
    ]
    deferred = [
        t
        for t in trials
        if t["picks"]["selected"] is None and t["picks"][arm] is not None
    ]
    return dict(
        **_paired(diffs),
        delivered_when_selected_refused=len(deferred),
        correct_when_selected_refused=sum(arm in t["success"] for t in deferred),
        incorrect_when_selected_refused=sum(arm not in t["success"] for t in deferred),
        wins=sum(
            "selected" in t["success"] and arm not in t["success"] for t in trials
        ),
        losses=sum(
            "selected" not in t["success"] and arm in t["success"] for t in trials
        ),
        identical_picks=sum(t["picks"]["selected"] == t["picks"][arm] for t in trials),
        both_delivered=len(both),
        both_success_selected=sum("selected" in t["success"] for t in both),
        both_success_control=sum(arm in t["success"] for t in both),
        utility_difference_coefficients={
            name: (methods["selected"][name] - methods[arm][name])
            * (1 if name == "success" else -1)
            for name in ("success", "incorrect", "abstain")
        },
    )


def _paper(rows: list[Row], key: str) -> Row:
    papers = [set(r["decision"][key]) for r in rows]
    must = [set(r["must"]) for r in rows]
    pairs = list(zip(papers, must, strict=True))
    return dict(
        contains_all=sum(m <= p for p, m in pairs),
        exact=sum(m == p for p, m in pairs),
        hits=sum(len(m & p) for p, m in pairs),
        extra_fields=sum(len(p - m) for p, m in pairs),
        no_paper=sum(not p for p in papers),
    )


def summarize(rows: list[Row]) -> Row:
    trials = [t for r in rows for t in r["trials"]]
    if not rows or any(len(r["trials"]) != N_POOLS for r in rows):
        raise ValueError("incomplete trial set")
    methods = {k: _totals(trials, k) for k in ARMS}

    def changes(before: str, after: str) -> int:
        return sum(
            set(r["decision"][before]) != set(r["decision"][after]) for r in rows
        )

    return dict(
        intents=len(rows),
        pools_per_intent=N_POOLS,
        trials=len(trials),
        upper_bound=sum(t["full_candidates"] > 0 for t in trials),
        preference_upper_bound=sum(t["preference_available"] for t in trials),
        paper={
            k: _paper(rows, k)
            for k in (
                "old_paper",
                "old_history_paper",
                "one_paper",
                "paper",
                "history_paper",
            )
        },
        history_changed=changes("paper", "history_paper"),
        old_history_changed=changes("old_paper", "old_history_paper"),
        one_vs_fifty_changed=changes("one_paper", "paper"),
        candidate_counts=dict(
            sorted(Counter(str(r["decision"]["paper_count"]) for r in rows).items())
        ),
        methods=methods,
        matched_direct=_matched_direct(trials),
        paired_vs={
            k: _compare(trials, rows, k, methods) for k in ARMS if k != "selected"
        },
        failure=dict(
            sorted(
                Counter(
                    t["selected_diagnosis"]
                    for t in trials
                    if t["selected_diagnosis"] != "success"
                ).items()
            )
        ),
    )


def run_split(split: str, pools: list[list[Fields]]) -> tuple[Row, list[Row]]:
    labels = load_labels(split)
    plans = [decide(r["brief"], r["goal"], pools) for r in labels]
    witness = digest(
        [
            [label["id"], j, *[picks[arm] for arm in LEGACY_ARMS]]
            for label, plan in zip(labels, plans, strict=True)
            for j, picks in enumerate(plan["picks"])
        ]
    )
    if split == "development" and witness != LEGACY_WITNESS:
        raise ValueError("historical choices do not match the frozen replay")
    rows = [evaluate(r, p, pools) for r, p in zip(labels, plans, strict=True)]
    return dict(
        **summarize(rows),
        legacy_choices_sha256=witness,
        fixture_sha256=FIXTURE_SHA[split],
    ), rows


def _write(out: Path, data: Any) -> str:
    encoded = (
        json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    with out.open("xb") as f:
        f.write(encoded)
    return sha256(encoded).hexdigest()


def run(out: Path, split: str = "development", expect_policy: str | None = None) -> Row:
    sources = source_hashes()
    pin = digest(sources)
    if expect_policy is not None and pin != expect_policy:
        raise ValueError("policy fingerprint mismatch before opening fixtures")
    pools = context_pools()
    if digest(pools) != POOL_SHA:
        raise ValueError("candidate order differs from the original study")
    out.mkdir(parents=True, exist_ok=False)
    stats: Row = {}
    files = {"pools.json": _write(out / "pools.json", pools)}
    for name in ["development", "blind"] if split == "all" else [split]:
        stats[name], rows = run_split(name, pools)
        filename = name + ".json"
        files[filename] = _write(out / filename, rows)
    if sources != source_hashes():
        raise ValueError("policy source changed during the run")
    report = dict(
        scope="Synthetic fitness field coverage on clean packages only. No human or live task outcomes.",
        protocol=dict(
            bootstrap_briefs=RESAMPLES,
            bootstrap_seed=1214,
            trial_unit="intent x ordered 24-candidate pool",
            history_prefix=HISTORY,
            reward="success - cost_incomplete * incorrect - cost_refusal * abstain",
            paired_direction="selected minus named arm",
            direct_threshold=DIRECT_THRESHOLD,
            candidate_index="zero based in pools.json",
            matched_direct="same number delivered by top raw scores; uniform expectation within tied boundary. Diagnostic only.",
            splits="development = prior evaluation; blind = separately authored synthetic briefs",
        ),
        policy_sha256=pin,
        source_sha256=sources,
        files_sha256=files,
        splits=stats,
    )
    _write(out / "summary.json", report)
    return report


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--split", choices=("development", "blind", "all"), default="development"
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--expect-policy")
    args = p.parse_args()
    print(
        json.dumps(
            run(args.out, args.split, args.expect_policy), ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
