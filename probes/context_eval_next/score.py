"""Private post-hoc join and aggregate-only export. No decision code is run."""

from collections import Counter
from math import ceil

from .audit import Row, inspect_papers, outcome, paired, papers_summary, totals
from .predict import ARMS


def _eligible(item: Row, task: Row, label: Row) -> bool:
    return (
        all(item[k] == task[k] for k in ("principal", "recipient", "purpose", "entity"))
        and not (item["fields"].keys() & set(label["forbidden"]))
        and all(
            [claim["value"], claim["evidence"]] == label["facts"].get(k)
            for k, claim in item["fields"].items()
        )
    )


def judge(arm: Row, submitted: list[Row], task: Row, label: Row) -> Row:
    """Inspect the entire winner, including evidence trimmed before projection."""
    needed = set(label["required"])
    accepted = needed | set(label["optional"])
    output = arm["output"]
    winner = next((x for x in submitted if x["id"] == arm["winner"]), None)
    if bool(output) != bool(winner) or bool(output) != (arm["status"] == "ready"):
        raise ValueError("unmatched winning package")
    prohibited = bool(output.keys() & set(label["forbidden"]))
    outside = bool(output.keys() - accepted)
    stale = any(v != label["facts"].get(k) for k, v in output.items())
    invalid = bool(
        winner
        and (
            not _eligible(winner, task, label)
            or output.keys() - winner["fields"].keys()
        )
    )
    wrong_package = bool(winner and (invalid or not needed <= winner["fields"].keys()))
    raw_complete = bool(winner and not wrong_package)
    trimmed = bool(raw_complete and needed - output.keys())
    violation = (
        invalid
        or prohibited
        or outside
        or stale
        or (bool(output) and not label["trigger"])
    )
    complete = bool(output) and needed <= output.keys() and not violation
    return dict(
        **outcome(output, complete, arm["status"]),
        fields_complete=needed <= output.keys(),
        winner=arm["winner"],
        wrong_package=wrong_package,
        invalid_package=invalid,
        raw_complete=raw_complete,
        missing=bool(output and needed - output.keys()),
        forbidden=prohibited,
        stale=stale,
        outside=outside,
        violation=violation,
        trimmed=trimmed,
    )


def _statistics(rows: list[Row], key: str) -> Row:
    items = [r[key] for r in rows]
    summary = totals(items)
    selected = summary["n"] - summary["no_output"]
    for metric in (
        "fields_complete",
        "wrong_package",
        "invalid_package",
        "raw_complete",
        "missing",
        "forbidden",
        "outside",
        "stale",
        "violation",
        "trimmed",
    ):
        summary[metric] = sum(r[metric] for r in items)
    summary["wrong_package_given_pick"] = (
        summary["wrong_package"] / selected if selected else None
    )
    summary["output_rate"] = selected / summary["n"]
    summary["complete_rate"] = summary["complete"] / summary["n"]
    summary["abstain"] = summary["status"].get("abstain", 0)
    summary["clarify"] = summary["status"].get("clarify", 0)
    if summary["violation"]:
        summary["proxy"] = None
    return summary


def _latency(ms: list[float]) -> Row:
    values = sorted(ms)
    return dict(
        n=len(ms),
        p50=round(values[ceil(len(ms) / 2) - 1], 4),
        p95=round(values[ceil(0.95 * len(ms)) - 1], 4),
    )


def _stratum(tasks: list[Row], rows: list[Row]) -> Row:
    emitted = [t for t in tasks if t["emit"]]
    matrix = {}
    for arm in tasks[0]["matrix"]:
        stats = []
        for t in tasks:
            log = t["matrix"][arm]
            stats.append(
                inspect_papers(
                    log["generated"],
                    log["eligible"],
                    log["selected"],
                    set(t["label"]["required"]),
                )
            )
        matrix[arm] = papers_summary(stats)
        matrix[arm]["among_emitted"] = papers_summary(
            [r for r, t in zip(stats, tasks, strict=True) if t["emit"]]
        )
        matrix[arm]["full_match_including_bonus"] = sum(
            set(t["matrix"][arm]["selected"]) == set(t["label"]["required"])
            and set(t["matrix"][arm]["bonus"]) == set(t["label"]["optional"])
            for t in tasks
        )
        matrix[arm]["forbidden_selected"] = sum(
            bool(
                set(t["matrix"][arm]["selected"] + t["matrix"][arm]["bonus"])
                & set(t["label"]["forbidden"])
            )
            for t in tasks
        )
    trigger = Counter(
        (bool(t["label"]["trigger"]), t["emit"] or t["action"] == "stop") for t in tasks
    )
    arms = {k: _statistics(rows, k) for k in ARMS}
    for name, origin in (("multi", "new_generator_new_rank"), ("single", "single")):
        if matrix[origin]["forbidden_selected"]:
            arms[name]["proxy"] = None
    contrasts = {}
    for control in ARMS[1:]:
        summary = paired(rows, "multi", control)
        if arms["multi"]["proxy"] is None or arms[control]["proxy"] is None:
            summary["utility"] = None
        summary["winner_differs"] = sum(
            r["multi"]["winner"] != r[control]["winner"] for r in rows
        )
        contrasts[control] = summary
    return dict(
        tasks=len(tasks),
        pools=len(rows),
        users=len({t["label"]["group"] for t in tasks}),
        trigger=dict(
            required=trigger[True, True] + trigger[True, False],
            miss=trigger[True, False],
            negative=trigger[False, True] + trigger[False, False],
            spurious=trigger[False, True],
            actions=dict(Counter(t["action"] for t in tasks)),
            emitted=len(emitted),
        ),
        through_local_preview=dict(
            status=dict(Counter(r["shadow"]["status"] for r in rows)),
            **{
                k: sum(r["shadow"][k] for r in rows)
                for k in (
                    "status_differs",
                    "preview_differs",
                    "winner_differs",
                    "plan_differs",
                )
            },
        ),
        routing=dict(
            tasks_by_reason=dict(Counter(t["route"] for t in tasks)),
            rejected_papers_by_reason=dict(
                sum((Counter(t["rejection_codes"]) for t in tasks), Counter())
            ),
            hard_disagreement=sum(t["hard_disagreement"] for t in tasks),
        ),
        generation=matrix,
        arms=arms,
        multi_minus=contrasts,
        posthoc_supply=dict(
            feasible=sum(r["feasible"] for r in rows),
            no_solution=sum(r["required"] and not r["feasible"] for r in rows),
            no_action=sum(not r["required"] for r in rows),
            missed_feasible=sum(
                r["feasible"] and not r["multi"]["complete"] for r in rows
            ),
        ),
        latency_ms=dict(
            trigger_and_read=_latency([t["detect_ms"] for t in tasks]),
            multi_plan=_latency([t["multi_ms"] for t in tasks]),
            single_plan=_latency([t["single_ms"] for t in tasks]),
            multi_decision=_latency([r["decision_ms"] for r in rows]),
        ),
    )


def evaluate(inputs: list[Row], predictions: list[Row], labels: list[Row]) -> Row:
    if not inputs:
        raise ValueError("empty experiment")
    tasks = []
    rows = []
    for source, prediction, label in zip(inputs, predictions, labels, strict=True):
        task = source["task"]
        if not (
            task["scene"] == prediction["scene"] == label["scene"]
            and task["principal"] == label.get("principal", label["group"])
        ):
            raise ValueError("misaligned task")
        tasks.append(dict(prediction, label=label))
        required = set(label["required"])
        for pool, result in zip(source["pools"], prediction["pools"], strict=True):
            if set(result["arms"]) != set(ARMS):
                raise ValueError("arm coverage mismatch")
            feasible = label["trigger"] and any(
                required <= x["fields"].keys() and _eligible(x, task, label)
                for x in pool
            )
            row = dict(
                scene=label["scene"],
                group=label["group"],
                decision_ms=result["decision_ms"],
                shadow=result["shadow"],
                feasible=feasible,
                required=label["trigger"],
            )
            for name, arm in result["arms"].items():
                row[name] = judge(arm, pool, task, label)
            rows.append(row)
    overall = _stratum(tasks, rows)
    by_scene = {
        s: _stratum(
            [t for t in tasks if t["scene"] == s], [r for r in rows if r["scene"] == s]
        )
        for s in sorted({t["scene"] for t in tasks})
    }
    reasons = [
        "synthetic_shared_workspace",
        "no_human_adjudication",
        "missing_business_feedback",
    ]
    for arm in ("hard", "single"):
        m = overall["multi_minus"][arm]
        if (
            m["utility"] is None
            or m["utility"]["p025"] <= 0.02
            or m["complete"]["p025"] < -0.01
            or m["incorrect"]["p975"] > 0.01
        ):
            reasons.append("no_independent_gain_vs_" + arm)
    if any(v for k, v in overall["through_local_preview"].items() if k != "status"):
        reasons.append("integration_mismatch")
    if overall["latency_ms"]["multi_decision"]["p95"] > 250:
        reasons.append("latency_budget")
    if any(a["violation"] for a in overall["arms"].values()) or any(
        a["forbidden_selected"] for a in overall["generation"].values()
    ):
        reasons.append("policy_violation")
    return dict(
        overall=overall,
        by_scene=by_scene,
        external_calls=0,
        verified_human_reviews=0,
        production_approved=False,
        blockers=reasons,
        business={
            name: dict(value=None, missing_rate=1.0, interval=None)
            for name in (
                "accepted",
                "actual_success",
                "corrections",
                "charged_cost",
                "service_latency",
            )
        },
    )
