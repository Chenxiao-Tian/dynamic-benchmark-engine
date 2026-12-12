#!/usr/bin/env python3
"""Recompute descriptive PAE aggregates from explicitly supplied public JSON files.

Reads two local snapshots, performs no network requests, and writes only to the
explicit output directory. A single/persistent difference is not a matched-task
effect: public aggregates do not provide per-agent task ID intersections.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
from collections import Counter
from pathlib import Path


SOURCE_URLS = {
    "leaderboard": "https://personalagenteval.com/assets/pae-current/shared/vj3/data/leaderboard.json?v=6d02d344a2f3",
    "secondary": "https://personalagenteval.com/assets/pae-current/shared/vj3/data/secondary.json?v=d3184323aa15",
}
METRICS = ("resolved", "outcome", "unaided", "correction_rate")


def read_json(path: Path) -> tuple[dict, dict]:
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return data, {"filename": path.name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def numeric(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def summarize(leaderboard: dict, secondary: dict) -> tuple[dict, list[dict]]:
    views = {}
    for name in ("overall", "single", "persistent"):
        rows = leaderboard["views"][name]["assistants"]
        by_id = {row["id"]: row for row in rows}
        if len(by_id) != len(rows):
            raise ValueError(f"Duplicate agent ID in view {name}")
        for row in rows:
            for metric in METRICS:
                if not numeric(row.get(metric)):
                    raise ValueError(f"Missing/non-numeric {name}/{row['id']}/{metric}; no imputation")
        views[name] = by_id
    ids = list(views["overall"])
    if any(set(views[name]) != set(ids) for name in views):
        raise ValueError("Agent ID sets differ across views; choose an explicit intersection policy")

    result = {
        "scope": "Public aggregate snapshot; this is not a Totem evaluation result",
        "source_internal_generated": leaderboard.get("generated"),
        "n_agents": len(ids),
        "aggregation": (
            "Unweighted macro mean over the same agent identifiers. Within each agent, "
            "single and persistent are different task sets. The difference is descriptive, "
            "not a matched-task effect, causal effect, or significance result."
        ),
        "view_metrics": {},
        "capability_macro_means": {},
        "coverage_exceptions": [],
        "time_bases": dict(Counter(row.get("time_basis") for row in views["overall"].values())),
        "interval_policy": leaderboard.get("interval_policy"),
        "secondary_version": secondary.get("version"),
        "secondary_confidence_intervals": secondary.get("confidence_intervals"),
    }
    for metric in METRICS:
        differences = [views["persistent"][i][metric] - views["single"][i][metric] for i in ids]
        result["view_metrics"][metric] = {
            "value_unit": "percent" if metric in ("resolved", "correction_rate") else "score out of 100",
            "difference_unit": "percentage points" if metric in ("resolved", "correction_rate") else "score points",
            "single_macro_pct": statistics.mean(views["single"][i][metric] for i in ids) * 100,
            "persistent_macro_pct": statistics.mean(views["persistent"][i][metric] for i in ids) * 100,
            "persistent_minus_single_pp": statistics.mean(differences) * 100,
            "n_increased": sum(d > 0 for d in differences),
            "n_decreased": sum(d < 0 for d in differences),
            "n_equal": sum(d == 0 for d in differences),
        }

    parent_ids = sorted({row[2] for row in secondary["parents"] if row[1] == "capability"})
    for parent_id in parent_ids:
        rows = [row for row in secondary["parents"] if row[1] == "capability" and row[2] == parent_id]
        if len({row[0] for row in rows}) != len(rows):
            raise ValueError(f"Duplicate capability parent row: {parent_id}")
        vals = [row[3] for row in rows if numeric(row[3])]
        result["capability_macro_means"][parent_id] = {
            "mean_score_out_of_100": statistics.mean(vals) if vals else None,
            "n_agents": len(vals),
            "unavailable_agent_count": len(rows) - len(vals),
        }

    csv_rows = []
    for agent_id in ids:
        overall = views["overall"][agent_id]
        single = views["single"][agent_id]
        persistent = views["persistent"][agent_id]
        if overall.get("coverage") is not None and overall["coverage"] < 1:
            result["coverage_exceptions"].append({
                "id": agent_id,
                "overall_coverage": overall["coverage"],
                "single_coverage": single.get("coverage"),
                "persistent_coverage": persistent.get("coverage"),
            })
        csv_rows.append({
            "agent_id": agent_id,
            "overall_resolved_pct": overall["resolved"] * 100,
            "single_resolved_pct": single["resolved"] * 100,
            "persistent_resolved_pct": persistent["resolved"] * 100,
            "persistent_minus_single_resolved_pp": (persistent["resolved"] - single["resolved"]) * 100,
            "single_avg_score": single["outcome"] * 100,
            "persistent_avg_score": persistent["outcome"] * 100,
            "overall_coverage": overall.get("coverage"),
            "single_coverage": single.get("coverage"),
            "persistent_coverage": persistent.get("coverage"),
            "time_basis": overall.get("time_basis"),
            "mean_seconds_per_task": overall.get("mean_seconds_per_task"),
        })
    return result, csv_rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leaderboard", required=True, type=Path)
    parser.add_argument("--secondary", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    leaderboard, lb_meta = read_json(args.leaderboard)
    secondary, sec_meta = read_json(args.secondary)
    result, csv_rows = summarize(leaderboard, secondary)
    result["sources"] = {
        "leaderboard": {**lb_meta, "url": SOURCE_URLS["leaderboard"]},
        "secondary": {**sec_meta, "url": SOURCE_URLS["secondary"]},
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.output_dir / "pae_summary.json"
    csv_path = args.output_dir / "pae_single_vs_persistent.csv"
    input_paths = {args.leaderboard.resolve(), args.secondary.resolve()}
    if summary_path.resolve() in input_paths or csv_path.resolve() in input_paths:
        raise ValueError("Output would overwrite an input snapshot")
    summary_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0]))
        writer.writeheader()
        writer.writerows(csv_rows)
    for metric in METRICS:
        row = result["view_metrics"][metric]
        print(f"{metric}: {row['single_macro_pct']:.3f} -> {row['persistent_macro_pct']:.3f}; delta {row['persistent_minus_single_pp']:+.3f} {row['difference_unit']}")
    print(f"Saved {summary_path} and {csv_path}")


if __name__ == "__main__":
    main()
