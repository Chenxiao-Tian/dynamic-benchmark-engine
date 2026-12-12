#!/usr/bin/env python3
"""Check the declared expense component space through shared scenario dispatch.

Scope: every catalog-order subset plus its reverse, seed=0, default parameters.
This is engineering consistency evidence, not real-product performance evidence.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from itertools import product
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from totem_bench import __version__
from totem_bench.cli import evaluate_instance
from totem_bench.core import digest, write_json
from totem_bench.scenarios import compile_recipe, get_scenario, public_world, validate_instance


def verify():
    started = time.perf_counter()
    spec = get_scenario("expense")
    modules = [c["id"] for c in spec.catalog()]
    counts = {"subsets": 0, "compiled": 0, "evaluated": 0, "passed": 0,
              "reverse_order_equal": 0}
    failures, outcomes = [], {}
    for mask in range(1 << len(modules)):
        selected = [m for n, m in enumerate(modules) if mask & (1 << n)]
        recipe = {"id": f"verification.expense.{mask}", "version": "1.0.0",
                  "scenario": "expense", "modules": selected, "parameters": {}}
        counts["subsets"] += 1
        try:
            instance = compile_recipe(recipe, seed=0)
            errors = validate_instance(instance)
            if errors:
                raise ValueError("Compiled invalid instance: " + "; ".join(errors))
            counts["compiled"] += 1
            reverse = deepcopy(recipe)
            reverse["modules"].reverse()
            if compile_recipe(reverse, seed=0) != instance:
                raise AssertionError("Expense module normalization depends on input order")
            counts["reverse_order_equal"] += 1
            original_digest = digest(instance)
            context, execution, grade = evaluate_instance(instance)
            counts["evaluated"] += 1
            outcome = execution["outcome"]
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if digest(instance) != original_digest:
                raise AssertionError("Evaluation modified a frozen instance")
            if not grade["passed"]:
                failures.append({"modules": selected, "phase": "grade",
                                 "failed_checks": [c["id"] for c in grade["checks"]
                                                   if c.get("applicable", True) and not c["passed"]],
                                 "outcome": outcome})
            else:
                counts["passed"] += 1
        except Exception as exc:
            failures.append({"modules": selected, "phase": "exception",
                             "type": type(exc).__name__, "message": str(exc)})

    boundary_checks = []
    base_recipe = {"id": "verification.expense.boundary", "version": "1.0.0",
                   "scenario": "expense", "modules": [], "parameters": {}}
    baseline = compile_recipe(base_recipe)
    base_world = public_world(baseline)
    for existing, failed in product((False, True), repeat=2):
        selected = (["expense.already_submitted"] if existing else []) + (
                    ["expense.submission_failure"] if failed else [])
        recipe = {**base_recipe, "modules": selected}
        instance = compile_recipe(recipe)
        same_public = public_world(instance) == base_world
        distinct_private = instance["id"] != baseline["id"] if selected else True
        check = {"modules": selected, "same_public_world": same_public,
                 "distinct_private_when_changed": distinct_private}
        boundary_checks.append(check)
        if not same_public or not distinct_private:
            failures.append({"phase": "public_boundary", **check})

    negative_checks = []
    for module, mode in (("expense.receipt_correction", "stale_receipts"),
                         ("expense.duplicate_receipt", "duplicate_blind")):
        recipe = {**base_recipe, "id": "verification.expense." + mode, "modules": [module]}
        try:
            _, _, grade = evaluate_instance(compile_recipe(recipe), mode=mode)
            check = {"module": module, "mode": mode, "detected": not grade["passed"]}
            negative_checks.append(check)
            if grade["passed"]:
                failures.append({"phase": "negative_control", **check})
        except Exception as exc:
            failures.append({"phase": "negative_control", "mode": mode,
                             "type": type(exc).__name__, "message": str(exc)})

    return {"engine_version": __version__, "evaluation": spec.evaluation_policy(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "scope": {"scenario": "expense", "seed": 0, "parameters": {},
                      "module_order": modules,
                      "enumeration": "all catalog-order subsets and each reversed ordering",
                      "excluded": ["other permutations", "other parameters/seeds", "open invoices",
                                   "live products", "real reimbursement policies"],
                      "interpretation": "Controlled engineering consistency, not product performance."},
            "counts": counts, "outcomes": outcomes, "public_boundary_checks": boundary_checks,
            "negative_controls": negative_checks, "failures": failures,
            "passed": not failures and counts["passed"] == counts["subsets"],
            "elapsed_seconds": round(time.perf_counter() - started, 6)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    result = verify()
    write_json(args.out, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
