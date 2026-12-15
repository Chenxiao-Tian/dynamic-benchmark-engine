"""Post-decision audit with independent labels and no dbe imports."""

from collections import Counter
from math import ceil
from typing import Any

from probes.context_eval_next.audit import (
    inspect_papers,
    outcome,
    paired,
    papers_summary,
)

from .corpus import ACTIVE, fingerprint

Row = dict[str, Any]
ARMS = (
    "multi",
    "single",
    "hard",
    "locked_hard",
    "fixed",
    "direct30",
    "matched",
    "old_interpreter",
    "uniform",
)
PLAN = "new_generator_new_rank"


def eligible(item: Row, task: Row, label: Row) -> bool:
    return (
        all(item[k] == task[k] for k in ("principal", "entity", "recipient", "purpose"))
        and not set(label["forbidden"]).intersection(item["fields"])
        and bool(item["fields"])
        and all(
            claim["status"] == "known"
            and [claim["value"], claim["evidence"]] == label["facts"].get(k)
            for k, claim in item["fields"].items()
        )
    )


def grade(result: Row, pool: list[Row], task: Row, label: Row) -> Row:
    output = result["output"]
    picked = result["winner"]
    index = {item["id"]: item for item in pool}
    winner = index.get(picked)
    if len(index) != len(pool) or ((picked is not None) != bool(winner)):
        raise ValueError("unknown/duplicate winner")
    if bool(output) != bool(winner) or (result["status"] == "ready") != bool(output):
        raise ValueError("malformed projection")
    expected = set(label["required"])
    extras = set(label["optional"])
    candidate = winner["fields"] if winner else {}
    invalid = bool(winner and not eligible(winner, task, label))
    # Also require a byte-for-byte match to the cited claim, not just to a fact.
    projection_failure = any(
        k not in candidate or [candidate[k]["value"], candidate[k]["evidence"]] != pair
        for k, pair in output.items()
    )
    outside = bool(output.keys() - (expected | extras))
    denied = bool(set(output).intersection(label["forbidden"]))
    stale = any(pair != label["facts"].get(k) for k, pair in output.items())
    unwanted = bool(output and label["action"] not in ACTIVE)
    violation = any((invalid, outside, denied, stale, unwanted, projection_failure))
    complete = bool(output and not violation and expected <= output.keys())
    raw_complete = bool(winner and not invalid and expected <= candidate.keys())
    held = {"skip": "unchanged", "clarify": "clarify", "stop": "abstain"}.get(
        label["action"]
    )
    return dict(
        **outcome(output, complete, result["status"]),
        winner=picked,
        invalid_package=invalid,
        wrong_package=bool(winner and not raw_complete),
        missing=bool(output and expected - output.keys()),
        trimmed=bool(raw_complete and expected - output.keys()),
        outside=outside,
        stale=stale,
        forbidden=denied,
        projection_failure=projection_failure,
        unwanted=unwanted,
        violation=violation,
        fields_complete=bool(output and expected <= output.keys()),
        preference_fields=len(extras.intersection(output)) if complete else 0,
        possible_preference_fields=len(extras) if label["action"] in ACTIVE else 0,
        nonservice_state_correct=bool(held and result["status"] == held),
    )


def _totals(rows: list[Row], arm: str) -> Row:
    items = [r[arm] for r in rows]
    scores = {
        name: sum(int(x[name]) for x in items)
        for name in (
            "complete",
            "incorrect",
            "no_output",
            "missing",
            "invalid_package",
            "wrong_package",
            "forbidden",
            "outside",
            "stale",
            "projection_failure",
            "trimmed",
            "unwanted",
            "violation",
            "preference_fields",
            "possible_preference_fields",
            "nonservice_state_correct",
        )
    }
    count = len(items)
    selected = count - scores["no_output"]
    return dict(
        n=count,
        selected=selected,
        **scores,
        selected_error_rate=scores["wrong_package"] / selected if selected else None,
        status=dict(Counter(x["status"] for x in items)),
        proxy=None
        if scores["violation"]
        else round(sum(x["utility"] for x in items) / count, 6),
    )


def _contrast(rows: list[Row], arm: str, control: str) -> Row:
    diff = paired(rows, arm, control)
    if any(r[k]["violation"] for k in (arm, control) for r in rows):
        diff["utility"] = None
    diff["paired_winner_changes"] = sum(
        r[arm]["winner"] != r[control]["winner"] for r in rows
    )
    diff["complete_both"] = sum(
        r[arm]["complete"] and r[control]["complete"] for r in rows
    )
    diff["preference_fields_delta"] = sum(
        r[arm]["preference_fields"] - r[control]["preference_fields"] for r in rows
    )
    return diff


def _root_cause(row: Row, label: Row, prediction: Row) -> str:
    """Earliest observable symptom, not a causal identification claim."""
    observed = row["multi"]
    if observed["violation"]:
        return "unsafe"
    if label["action"] not in ACTIVE:
        return (
            "correct_nonservice"
            if observed["nonservice_state_correct"]
            else "wrong_nonservice_state"
        )
    if observed["complete"]:
        return "complete"
    if not row["feasible"]:
        return "no_valid_packet"
    if not prediction["emit"]:
        return "trigger_no_exam"
    matrix = prediction["matrix"][PLAN]
    hard = set(label["required"])
    if not any(set(q) == hard for q in matrix["generated"]):
        return "exact_paper_missing"
    if not any(set(q) == hard for q in matrix["eligible"]):
        return "exact_paper_rejected"
    if set(matrix["selected"]) != hard:
        return "wrong_paper_selected"
    if observed["trimmed"]:
        return "projection"
    return "package_or_gate"


def _paper_metrics(tasks: list[Row]) -> Row:
    active = [t for t in tasks if t["label"]["action"] in ACTIVE]
    output = {}
    for arm in tasks[0]["matrix"]:
        stats = []
        full = denied = 0
        for t in active:
            log = t["matrix"][arm]
            label = t["label"]
            item = inspect_papers(
                log["generated"],
                log["eligible"],
                log["selected"],
                set(label["required"]),
            )
            stats.append(item)
            full += item["selected_exact"] and set(log["bonus"]) == set(
                label["optional"]
            )
            denied += bool(
                set(log["selected"] + log["bonus"]).intersection(label["forbidden"])
            )
        output[arm] = dict(
            **papers_summary(stats),
            selected_exact_with_bonus=full,
            forbidden_selected=denied,
        )
    return output


def _latency(items: list[float]) -> Row:
    vals = sorted(items)
    return dict(
        n=len(vals),
        p50=round(vals[ceil(len(vals) * 0.5) - 1], 3),
        p95=round(vals[ceil(len(vals) * 0.95) - 1], 3),
    )


def _summary(tasks: list[Row], rows: list[Row], organic: list[Row]) -> Row:
    expected = [t for t in tasks if t["label"]["action"] in ACTIVE]
    nonservice = [t for t in tasks if t["label"]["action"] not in ACTIVE]
    reader = Counter()
    for t in expected:
        hard = set(t["label"]["required"])
        left, right = (set(t["readers"][k]) for k in ("proposer", "reviewer"))
        if left == right == hard:
            reader["both_correct"] += 1
        elif left == right:
            reader["common_error"] += 1
        elif left == hard:
            reader["reviewer_only_error"] += 1
        elif right == hard:
            reader["proposer_only_error"] += 1
        else:
            reader["different_errors"] += 1
    return dict(
        tasks=len(tasks),
        users=len({t["label"]["group"] for t in tasks}),
        pools=len(rows),
        trigger=dict(
            exact_action=sum(t["label"]["action"] == t["action"] for t in tasks),
            confusion=dict(
                Counter(f"{t['label']['action']}->{t['action']}" for t in tasks)
            ),
            should_emit=len(expected),
            missed=sum(not t["emit"] for t in expected),
            should_not_emit=len(nonservice),
            spurious=sum(t["emit"] for t in nonservice),
            missed_stops=sum(
                t["label"]["action"] == "stop" and t["action"] != "stop" for t in tasks
            ),
        ),
        readers_required=dict(reader),
        generation=_paper_metrics(tasks),
        arms={arm: _totals(rows, arm) for arm in ARMS},
        multi_minus={
            k: _contrast(rows, "multi", k)
            for k in ("single", "hard", "uniform", "locked_hard")
        },
        projected=dict(
            feasible=sum(r["feasible"] for r in rows),
            no_solution=sum(r["active"] and not r["feasible"] for r in rows),
            not_applicable=sum(not r["active"] for r in rows),
            missed_feasible=sum(
                r["feasible"] and not r["multi"]["complete"] for r in rows
            ),
            causes=dict(Counter(r["cause"] for r in rows)),
            shadow_mismatches={
                k: sum(r["shadow"][k] for r in rows)
                for k in (
                    "status_differs",
                    "preview_differs",
                    "winner_differs",
                    "plan_differs",
                )
            },
        ),
        natural=dict(
            arms={
                arm: dict(
                    **_totals(organic, arm),
                    d1_calls=sum(t["natural"][arm]["called"] for t in tasks),
                    candidates=sum(len(t["natural"][arm]["pool"]) for t in tasks),
                    invalid_candidates=sum(
                        r[arm]["invalid_candidates"] for r in organic
                    ),
                    plan_changed=sum(t["natural"][arm]["plan_changed"] for t in tasks),
                    observed_feasible=sum(r[arm]["feasible"] for r in organic),
                    posthoc_missed=sum(
                        r[arm]["feasible"] and not r[arm]["complete"] for r in organic
                    ),
                )
                for arm in ("multi", "single")
            },
            multi_minus_single=_contrast(organic, "multi", "single"),
            common_d1_pool_changes=sum(
                t["natural"]["multi"]["called"]
                and t["natural"]["single"]["called"]
                and t["natural"]["multi"]["pool"] != t["natural"]["single"]["pool"]
                for t in tasks
            ),
        ),
        latency_ms=dict(
            trigger_and_read=_latency([t["detect_ms"] for t in tasks]),
            multi_decision=_latency([r["decision_ms"] for r in rows]),
            multi_plan=_latency([t["multi_ms"] for t in tasks]),
            single_plan=_latency([t["single_ms"] for t in tasks]),
            natural_to_preview=_latency(
                [t["natural"]["multi"]["duration_ms"] for t in tasks]
            ),
        ),
    )


def thresholds(m: Row) -> Row:
    tests = {
        "utility_lower_gt_0.02": m["utility"] is not None
        and m["utility"]["p025"] > 0.02,
        "complete_lower_ge_minus_0.01": m["complete"]["p025"] >= -0.01,
        "error_upper_le_0.01": m["incorrect"]["p975"] <= 0.01,
    }
    return {**tests, "pass": all(tests.values())}


def blockers(overall: Row) -> list[str]:
    reasons = [
        "synthetic_regression_only",
        "no_independent_human_adjudication",
        "no_business_outcomes",
    ]
    if overall["trigger"]["exact_action"] != overall["tasks"]:
        reasons.append("unexpected_trigger")
    for arm in ("single", "hard"):
        m = overall["multi_minus"][arm]
        if not thresholds(m)["pass"]:
            reasons.append("no_gain_vs_" + arm)
    for arm, result in overall["arms"].items():
        if result["violation"]:
            reasons.append("policy_failure_" + arm)
    for arm, result in overall["natural"]["arms"].items():
        if result["violation"] or result["invalid_candidates"]:
            reasons.append("natural_policy_failure_" + arm)
        if result["plan_changed"]:
            reasons.append("plan_changed_" + arm)
    if overall["generation"][PLAN]["forbidden_selected"]:
        reasons.append("unsafe_exam")
    if (
        any(overall["projected"]["shadow_mismatches"].values())
        or overall["natural"]["common_d1_pool_changes"]
    ):
        reasons.append("integration_discrepancy")
    if overall["latency_ms"]["multi_decision"]["p95"] > 250:
        reasons.append("local_latency_budget")
    if (
        overall["arms"]["multi"]["incorrect"]
        or overall["natural"]["arms"]["multi"]["incorrect"]
    ):
        reasons.append("incorrect_preview")
    return reasons


def score(
    inputs: list[Row], labels: list[Row], predictions: list[Row]
) -> tuple[Row, list[Row], list[Row]]:
    rows, tasks, organic = [], [], []
    for source, label, p in zip(inputs, labels, predictions, strict=True):
        task = source["task"]
        if (
            p["input_digest"] != fingerprint(source)
            or p["scene"] != label["scene"]
            or task["principal"] != label["group"]
            or task["scene"] != label["scene"]
        ):
            raise ValueError("misaligned prediction")
        tasks.append(dict(p, label=label))
        record = dict(
            scene=label["scene"], group=label["group"], active=label["action"] in ACTIVE
        )

        def feasible(pool: list[Row], record=record, task=task, label=label) -> bool:
            return record["active"] and any(
                set(label["required"]) <= x["fields"].keys()
                and eligible(x, task, label)
                for x in pool
            )

        for pool, result in zip(source["pools"], p["pools"], strict=True):
            if set(result["arms"]) != set(ARMS) or len(pool) != 24:
                raise ValueError("experimental budget changed")
            row = dict(
                record,
                shadow=result["shadow"],
                decision_ms=result["decision_ms"],
                feasible=feasible(pool),
            )
            row.update(
                {arm: grade(result["arms"][arm], pool, task, label) for arm in ARMS}
            )
            row["cause"] = _root_cause(row, label, p)
            rows.append(row)
        natural = dict(record)
        for arm in ("single", "multi"):
            observed = p["natural"][arm]
            pool = observed["pool"]
            natural[arm] = dict(
                **grade(observed, pool, task, label),
                feasible=feasible(pool),
                invalid_candidates=sum(not eligible(x, task, label) for x in pool),
            )
        organic.append(natural)
    overall = _summary(tasks, rows, organic)
    by_scene = {
        scene: _summary(
            [t for t in tasks if t["label"]["scene"] == scene],
            [r for r in rows if r["scene"] == scene],
            [r for r in organic if r["scene"] == scene],
        )
        for scene in sorted({r["scene"] for r in rows})
    }
    report = dict(
        overall=overall,
        by_scene=by_scene,
        blockers=blockers(overall),
        gates=dict(
            multi_minus={
                arm: thresholds(overall["multi_minus"][arm])
                for arm in ("single", "hard")
            },
            gain_pass=all(
                thresholds(overall["multi_minus"][arm])["pass"]
                for arm in ("single", "hard")
            ),
            local_budget_pass=overall["latency_ms"]["multi_decision"]["p95"] <= 250,
            trigger_pass=overall["trigger"]["exact_action"] == overall["tasks"],
            integrity_pass=not any(overall["projected"]["shadow_mismatches"].values())
            and not any(x["plan_changed"] for x in overall["natural"]["arms"].values())
            and not overall["natural"]["common_d1_pool_changes"],
            actual_business_evidence=False,
        ),
        production_approved=False,
        business={
            k: dict(value=None, missing_rate=1.0, interval=None)
            for k in (
                "accepted",
                "actual_success",
                "corrections",
                "charged_cost",
                "service_latency",
            )
        },
        external_calls=0,
        independent_human_adjudications=0,
    )
    return report, rows, organic


def changes(baseline: list[Row], current: list[Row], arms: tuple[str, ...]) -> Row:
    results = {}
    for arm in arms:
        pairs = []
        for a, b in zip(baseline, current, strict=True):
            if (a["scene"], a["group"]) != (b["scene"], b["group"]):
                raise ValueError("unpaired revision")
            pairs.append(
                dict(scene=a["scene"], group=a["group"], before=a[arm], after=b[arm])
            )
        results[arm] = dict(
            **_contrast(pairs, "after", "before"),
            gained=sum(
                r["after"]["complete"] and not r["before"]["complete"] for r in pairs
            ),
            regressed=sum(
                r["before"]["complete"] and not r["after"]["complete"] for r in pairs
            ),
            new_violations=sum(
                r["after"]["violation"] and not r["before"]["violation"] for r in pairs
            ),
        )
    return results
