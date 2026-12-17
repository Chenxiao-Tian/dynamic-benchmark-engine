"""Deterministic scope-change study with a direct, independently written truth table."""

import itertools
import json
from collections import Counter
from copy import deepcopy

from dbe import r34
from probes.r34_examples import cases
from probes.r34_replay import proposed, task_for


def matrix():
    # Cross both sides of a group-size and evening threshold, including equality.
    example = cases()[0]
    for spec in example["merchant"]["versions"].values():
        r = spec["rules"][0]
        r["when"] = {
            "all": [r["when"], {"field": "slot", "op": ">=", "value": "19:00"}]
        }
        r["why"] = "达到团体人数门槛且进入晚场才要求电话"
    stats = Counter()
    for size, clock, step in itertools.product(
        [4, 5, 6, 7], ["18:59", "19:00", "19:30"], range(3)
    ):
        story = deepcopy(example)
        story["observations"][0]["text"] = f"确认 party={size}"
        story["observations"][1]["text"] = f"确认 slot={clock}"
        q = task_for(story, story["steps"][step])
        # Independent reference uses only the three input axes.
        needed = size >= (7 if step == 0 else 5) and clock >= "19:00"
        covered = size >= (5 if step == 2 else 7) and clock >= "19:00"
        expected = dict(party=str(size), slot=clock, guide="普通话")
        if needed and covered:
            expected["phone"] = "模拟分机 063"
        status = "needs_consent" if needed and not covered else "ready"
        stats["cases"] += 1
        stats[status] += 1
        for mode in ("intersection", "strict"):
            task = dict(q, carryover=mode)
            plan = r34.prepare(task)
            packet = r34.evaluate(
                dict(
                    task=task,
                    expected_plan_id=plan["plan_id"],
                    recheck_at=task["as_of"],
                    candidates=[proposed(task, expected)],
                )
            )
            if (
                plan["eligible"] == expected
                and plan["status"] == status
                and ("phone" in plan["need"]["required"]) == needed
                and packet["status"] == status
                and packet["packet"] == (expected if status == "ready" else {})
            ):
                stats[mode + "_matched"] += 1
            elif "phone" in plan["eligible"] and "phone" not in expected:
                stats[mode + "_extra"] += 1
            elif "phone" in expected and "phone" not in plan["eligible"]:
                stats[mode + "_missed"] += 1
            else:
                raise AssertionError((mode, size, clock, step))
        # Counterfactual policy that only checks if a field existed in v1.
        if needed and not covered:
            stats["name_only_extra"] += 1
        else:
            stats["name_only_matched"] += 1
    return dict(stats)


if __name__ == "__main__":
    print(json.dumps(matrix(), indent=2, sort_keys=True))
