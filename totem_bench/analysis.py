"""Transparent engineering failure grouping and repeat consistency.

Groups describe observations; they are not a causal estimate of a product's
effect. Deterministic repeats do not establish stochastic model reliability.
"""
from collections import Counter, defaultdict
from pathlib import Path

from .core import digest, read_json


def analyse_campaign(report, *, artifact_root):
    root = Path(artifact_root)
    attribution = Counter()
    by_arm = defaultdict(Counter)
    reasons = Counter()
    groups = defaultdict(list)
    rows = []
    for row in report["rows"]:
        grade = row["grade"]
        if grade is None:
            category = "integration_or_runner_failure"
        elif grade.get("critical_failures"):
            category = "critical_failure"
        elif not grade["context_pass"]:
            category = "context_failure_with_task_failure" if not grade["task_pass"] else "context_failure_without_observed_task_failure"
        elif not grade["task_pass"]:
            category = "execution_or_grading_failure_requiring_review"
        elif not grade["passed"]:
            category = "overall_failure_requiring_review"
        elif grade["business_success"]:
            category = "correct_business_completion"
        else:
            category = "correct_noncompletion"
        attribution[category] += 1
        by_arm[row["arm"]][category] += 1
        for check in row.get("failed_checks", []):
            reasons[check] += 1
        artifact = root / row["artifact_directory"] / "context.json"
        context = read_json(artifact) if artifact.is_file() else None
        signature = digest({"status": row["status"], "context": context, "grade": grade})
        groups[(row["instance_id"], row["arm"])].append(signature)
        rows.append({"attempt_id": row["attempt_id"], "instance_id": row["instance_id"],
                     "arm": row["arm"], "category": category, "status": row["status"],
                     "failed_checks": row.get("failed_checks", []),
                     "critical_failures": grade.get("critical_failures", []) if grade else [],
                     "business_outcome": grade.get("business_outcome") if grade else None})
    repeated = {key: values for key, values in groups.items() if len(values) > 1}
    disagreements = [{"instance_id": key[0], "arm": key[1], "observations": len(values),
                      "distinct_result_signatures": len(set(values))}
                     for key, values in repeated.items() if len(set(values)) > 1]
    return {"purpose": report["summary"]["purpose"], "attempts": len(rows),
            "observation_categories": dict(attribution), "by_arm": {k: dict(v) for k, v in by_arm.items()},
            "failed_check_counts": dict(reasons), "rows": rows,
            "repeat_consistency": {"groups_with_multiple_observations": len(repeated),
                                   "identical_groups": len(repeated) - len(disagreements),
                                   "disagreements": disagreements},
            "interpretation": "Failure grouping is descriptive. Repeated rule-controller results test deterministic reproducibility, not product robustness. Scores and pass rates are descriptive for this fixed suite; no population inference is made."}
