"""Compare frozen legacy controls, V1 and V2 on the same ordered candidates.

`--split known` replays development and the former blind split as regressions.
After recording policy_sha256, pass it via `--expect-policy SHA --split all`.
The complete/sufficient structured goal is a post-hoc oracle. It is strictly
separate from selection, and is not an estimate of real customer performance.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from dbe.intent import FITNESS_ALIASES
from dbe.selection import FITNESS_LABELS, choose_fields, make_plan
from dbe.wire import digest
from probes import context_study as study
from probes.context_controls import (
    FIELDS,
    GOAL,
    HISTORY,
    LEGACY_ARMS,
    Fields,
    context_pools,
)

Row = dict[str, Any]
Pools = list[list[Fields]]
V1_PIN = "80406c9fe8011cb66c383ce6cdb9a38d42e75225b47ba7829422b7ec5948b479"
V1_RECORDS = {
    "development": "4fe720226b6e799f6e7901a65532fa5a9aec7003b7710a6a477000ec673f3948",
    "blind": "e6ef6ed01a7702c261ca9751002029c490064444c67a829d546de223e8577275",
}
CONFIRM_SHA = "ff87859db48c07e92e1c3d311a926de8b00d8c2ff111f249fe7e9d2ac2540620"
SPLITS = {
    "known": ("development", "blind"),
    "all": ("development", "blind", "confirm"),
    "confirm": ("confirm",),
    "development": ("development",),
    "blind": ("blind",),
}


def _sources() -> dict[str, str]:
    sources = study.source_hashes()
    if digest(sources) != V1_PIN:
        raise ValueError("frozen V1 sources changed")
    for name in ("dbe/intent_v2.py", "probes/context_confirm.py"):
        sources[name] = sha256((study.ROOT / name).read_bytes()).hexdigest()
    return sources


def _labels(split: str) -> list[Row]:
    if split != "confirm":
        return study.load_labels(split)
    if len(CONFIRM_SHA) != 64:
        raise ValueError("confirmation set not yet sealed")
    path = study.ROOT / "checks/fixtures/context_confirm.json"
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != CONFIRM_SHA:
        raise ValueError("confirmation fixture changed")
    rows: list[Row] = json.loads(raw)
    if (
        not rows
        or len({r["id"] for r in rows}) != len(rows)
        or len({r["brief"] for r in rows}) != len(rows)
    ):
        raise ValueError("empty or duplicate confirmation case")
    prior = {r["brief"] for name in SPLITS["known"] for r in study.load_labels(name)}
    for r in rows:
        if not (
            r["brief"].strip()
            and r["brief"] not in prior
            and r["goal"] in GOAL
            and len(r["must"]) == len(set(r["must"])) == 3
            and r["extra"] not in r["must"]
            and set([*r["must"], r["extra"]]) <= set(FIELDS)
        ):
            raise ValueError(f"unexpected or reused confirmation label: {r['id']}")
    return rows


def _plan(brief: str, count: int) -> Row:
    from dbe.intent_v2 import parse_intent

    return make_plan(
        parse_intent(brief, FITNESS_ALIASES), FITNESS_LABELS, set(FITNESS_LABELS), count
    )


def _proposal_checks(plan: Row, must: set[str]) -> Row:
    candidates = plan["papers"]
    allowed = [q for q in candidates if q["eligible"]]
    return dict(
        any_cover=any(must.issubset(q["fields"]) for q in candidates),
        any_exact=any(must == set(q["fields"]) for q in candidates),
        eligible_cover=any(must.issubset(q["fields"]) for q in allowed),
        eligible_exact=any(must == set(q["fields"]) for q in allowed),
        tied_best=bool(allowed)
        and sum(q["score"] == allowed[0]["score"] for q in allowed) > 1,
    )


def decide(brief: str, goal: str, pools: Pools) -> tuple[Row, Row, Row]:
    """Collect all actual decisions, without a case id, field labels or feedback."""
    first = study.decide(brief, goal, pools)
    plan = _plan(brief, 50)
    one = _plan(brief, 1)
    history = _plan(HISTORY + brief, 50)
    picks = []
    for pool, old in zip(pools, first["picks"], strict=True):
        direct = choose_fields(plan, list(pool), direct=True)
        score = sum(plan["weights"][f] for f in (direct or ()))
        choices = {k: old[k] for k in LEGACY_ARMS}
        choices.update(
            direct=direct,
            direct_threshold=direct if score >= study.DIRECT_THRESHOLD else None,
            selected=choose_fields(plan, list(pool)),
            single=choose_fields(one, list(pool)),
        )
        if any(c is not None and c not in pool for c in choices.values()):
            raise ValueError("V2 selected a package outside the supplied pool")
        picks.append(choices)
    second = dict(
        first,
        status=plan["status"],
        required=plan["required"],
        weights=plan["weights"],
        optional=plan["optional"],
        forbidden=plan["forbidden"],
        unclear=plan["unclear"],
        paper=plan["selected"],
        paper_count=len(plan["papers"]),
        papers_digest=digest(plan["papers"]),
        one_paper=one["selected"],
        history_paper=history["selected"],
        picks=picks,
    )
    return first, second, plan


def _structured_diagnostic(labels: list[Row], pools: Pools) -> Row:
    """Only after evaluation, replace parsing with perfectly specified requirements."""
    trials = []
    for row in labels:
        needs = dict(
            required=list(row["must"]),
            optional=[row["extra"]],
            forbidden=[],
            unclear=[],
        )
        ideal = make_plan(needs, FITNESS_LABELS, set(FITNESS_LABELS), 1)
        if set(ideal["selected"]) != set(row["must"]):
            raise ValueError("structured requirements were not covered")
        for pool in pools:
            winner = choose_fields(ideal, list(pool))
            ok = winner is not None and set(row["must"]).issubset(winner)
            trials.append(
                dict(
                    picks={"structured": winner},
                    success=["structured"] if ok else [],
                    preference=["structured"]
                    if ok and row["extra"] in (winner or ())
                    else [],
                )
            )
    return study._totals(trials, "structured")


def _paired_v1(prior: list[Row], current: list[Row], methods: Row) -> Row:
    merged = []
    for v1, v2 in zip(prior, current, strict=True):
        if v1["id"] != v2["id"]:
            raise ValueError("wrong intent alignment")
        trials = []
        for a, b in zip(v1["trials"], v2["trials"], strict=True):
            if a["pool"] != b["pool"]:
                raise ValueError("unmatched pools")
            trials.append(
                dict(
                    picks={
                        "v1": a["picks"]["selected"],
                        "selected": b["picks"]["selected"],
                    },
                    success=[
                        k
                        for k, t in (("v1", a), ("selected", b))
                        if "selected" in t["success"]
                    ],
                )
            )
        merged.append(dict(trials=trials))
    return study._compare(
        [t for row in merged for t in row["trials"]], merged, "v1", methods
    )


def _utility_comparisons(prior: list[Row], current: list[Row]) -> Row:
    """Paired sensitivity for +1 success, -1 missing, -0.2 refusal, per trial."""

    def units(row: Row, arm: str) -> int:
        return sum(
            5 if arm in t["success"] else -1 if t["picks"][arm] is None else -5
            for t in row["trials"]
        )

    contrasts = {}
    for key in ("v1_selected", "old_selected", "direct", "direct_threshold", "single"):
        diffs = [
            units(b, "selected")
            - (units(a, "selected") if key == "v1_selected" else units(b, key))
            for a, b in zip(prior, current, strict=True)
        ]
        summary = study._paired(diffs)
        for k in ("delta", "p025", "p975"):
            summary[k] /= 5
        contrasts[key] = summary
    return contrasts


def run_split(split: str, pools: Pools) -> tuple[Row, list[Row], list[Row]]:
    labels = _labels(split)
    runs = [decide(row["brief"], row["goal"], pools) for row in labels]
    prior = []
    current = []
    for label, (first, second, plan) in zip(labels, runs, strict=True):
        prior.append(study.evaluate(label, first, pools))
        scored = study.evaluate(label, second, pools)
        scored["proposal_checks"] = _proposal_checks(plan, set(label["must"]))
        current.append(scored)
    v1 = study.summarize(prior)
    v2 = study.summarize(current)
    v2["proposal_checks"] = {
        key: sum(r["proposal_checks"][key] for r in current)
        for key in current[0]["proposal_checks"]
    }
    v2["exact_optional"] = sum(
        set(row["decision"]["optional"]) == {row["extra"]} for row in current
    )
    v2["hard_and_optional_exact"] = sum(
        not row["missing"]
        and not row["excess"]
        and set(row["decision"]["optional"]) == {row["extra"]}
        for row in current
    )
    v2["utility_selected_minus"] = _utility_comparisons(prior, current)
    v2["status_counts"] = dict(Counter(row["decision"]["status"] for row in current))
    if any(v1["methods"][k] != v2["methods"][k] for k in LEGACY_ARMS):
        raise ValueError("controls diverged")
    paired = _paired_v1(
        prior,
        current,
        dict(v1=v1["methods"]["selected"], selected=v2["methods"]["selected"]),
    )
    oracle = _structured_diagnostic(labels, pools)
    if (
        oracle["success"] != v2["upper_bound"]
        or oracle["with_preference"] != v2["preference_upper_bound"]
    ):
        raise ValueError(
            "post-hoc structured goal failed to reach the clean-pool bound"
        )
    return (
        dict(
            fixture_sha256=study.FIXTURE_SHA.get(split, CONFIRM_SHA),
            v1=v1,
            v2=v2,
            v2_selected_minus_v1_selected=paired,
            posthoc_perfect_structured_goal=oracle,
        ),
        prior,
        current,
    )


def run(out: Path, split: str = "known", expect_policy: str | None = None) -> Row:
    sources = _sources()
    pin = digest(sources)
    if expect_policy is not None and pin != expect_policy:
        raise ValueError("policy fingerprint mismatch before opening fixtures")
    pools = context_pools()
    if digest(pools) != study.POOL_SHA:
        raise ValueError("candidate pool drift")
    out.mkdir(parents=True, exist_ok=False)
    files = {"pools.json": study._write(out / "pools.json", pools)}
    stats: Row = {}
    for name in SPLITS[split]:
        stats[name], prior, current = run_split(name, pools)
        for key, rows in [("v1", prior), ("v2", current)]:
            filename = f"{name}.{key}.json"
            sha = study._write(out / filename, rows)
            if key == "v1" and name in V1_RECORDS and sha != V1_RECORDS[name]:
                raise ValueError("frozen V1 record mismatch")
            files[filename] = sha
    if sources != _sources():
        raise ValueError("policy changed during execution")
    report = dict(
        scope="Synthetic fitness field coverage only. No real users, authorized-grant claims or downstream outcomes.",
        protocol=dict(
            bootstrap_briefs=study.RESAMPLES,
            bootstrap_seed=1214,
            history_prefix=HISTORY,
            trial_unit="intent x 24-candidate pool, 32 pools per intent",
            candidate_index="zero based in pools.json",
            methods="old_* and fixed = legacy; selected = 50 papers; single = one paper; direct = same signal without paper filter",
            direct_threshold=study.DIRECT_THRESHOLD,
            matched_direct="diagnostic same delivered count using score ordering and uniform tie expectation",
            splits="development and blind are regressions; only the first confirm run is held out",
            posthoc="Independent perfect field labels replace the parser after selection. Ceiling only.",
            utility_selected_minus="V2 selected minus comparator: +1 correct, -1 incomplete, -0.2 refused. Paired resampling by brief. Hypothetical units only.",
            reward="success - incomplete_cost * incorrect - refusal_cost * abstain",
        ),
        policy_sha256=pin,
        v1_policy_sha256=V1_PIN,
        source_sha256=sources,
        files_sha256=files,
        splits=stats,
    )
    study._write(out / "summary.json", report)
    return report


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--split", choices=tuple(SPLITS), default="known")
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
