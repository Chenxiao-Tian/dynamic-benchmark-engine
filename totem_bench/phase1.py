"""Build and verify the phase-one evidence bundle, with honest gate status.

python -m totem_bench.phase1 build --out local-runs/phase1
python -m totem_bench.phase1 verify --bundle local-runs/phase1

No network, real business actions, or model API calls are made. Review-candidate
instances are generated and checked against explicit authored literals, but are
never sent to a candidate or reference Context interpreter by this builder.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import platform
import sys

from . import __version__
from .cli import evaluate_instance, export_instance
from .core import canonical_json, digest, read_json
from .phase1_cases import CASESET_VERSION, RELATIONS, definitions
from .scenarios import catalog, compile_recipe, evaluation_policy, scenario_for_instance, validate_instance

BASELINE_COMMIT = "69a6c0232ea84d9b48fd0f64dee515a32cc7497c"
BUNDLE_VERSION = "phase1-bundle-1.0.0"


def write_json(path, value):
    """Stable artifact bytes even when a producer iterates over Python sets."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return path


def _get(value, path):
    for part in path.split("."):
        value = value[part]
    return value


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _csv(path, rows, columns):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in columns})


def _coverage(cases):
    result = {}
    for domain, scenarios in (("rescheduling", ("dinner", "meeting")), ("expense", ("expense",))):
        registered = catalog(domain)
        mids = [m["id"] for m in registered]
        subset = [c for c in cases if c["scenario"] in scenarios]
        development = [c for c in subset if c["split"] == "development"]
        valid_pairs, invalid_pairs = [], []
        for a, b in combinations(mids, 2):
            selected = {a, b}
            # Pair coverage includes the explicit prerequisites of each pair.
            for item in registered:
                if item["id"] in selected:
                    selected.update(p for p in item["prerequisites"] if p in mids)
            closed = [mid for mid in mids if mid in selected]
            recipe = {"id": "pair-coverage", "version": "1.0.0", "scenario": scenarios[0],
                      "modules": closed, "parameters": {}}
            try:
                compile_recipe(recipe)
            except ValueError as exc:
                invalid_pairs.append({"modules": [a, b], "reason": str(exc)})
            else:
                covered = [c["case_id"] for c in development if selected <= set(c["recipe"]["modules"])]
                valid_pairs.append({"modules": [a, b], "prerequisite_closure": closed, "development_cases": covered})
        result[domain] = {
            "registered_components": len(mids), "development_cases": len(development),
            "review_candidate_cases": len(subset) - len(development),
            "component_coverage": {mid: [c["case_id"] for c in development if mid in c["recipe"]["modules"]] for mid in mids},
            "valid_pair_denominator": len(valid_pairs),
            "covered_pairs_in_frozen_development_suite": sum(bool(p["development_cases"]) for p in valid_pairs),
            "valid_pairs": valid_pairs, "incompatible_pairs": invalid_pairs,
            "interpretation": "Frozen-suite pair coverage, not all-parameter or arbitrary-language coverage. Exhaustive synthetic combination checks are reported separately.",
        }
    return result


def _rejected_recipes():
    examples = [
        ("reinstate_without_withdraw", "dinner", ["reinstate_time"], {}),
        ("reverse_dependency_order", "dinner", ["reinstate_time", "withdraw_time"], {}),
        ("conflicting_availability", "dinner", ["availability_flip", "no_availability"], {}),
        ("duplicate_component", "meeting", ["withdraw_time", "withdraw_time"], {}),
        ("cross_domain_module", "dinner", ["expense.receipt_correction"], {}),
        ("unknown_module", "expense", ["expense.unknown"], {}),
        ("invalid_duration", "meeting", [], {"duration_minutes": 0}),
        ("invalid_amount", "expense", [], {"receipt_a_cents": 0}),
    ]
    results = []
    for name, scene, modules, parameters in examples:
        recipe = {"id": "reject." + name, "version": "1.0.0", "scenario": scene,
                  "modules": modules, "parameters": parameters}
        try:
            compile_recipe(recipe)
        except ValueError as exc:
            results.append({"name": name, "recipe": recipe, "expected": "ValueError", "passed": True, "reason": str(exc)})
        else:
            results.append({"name": name, "recipe": recipe, "expected": "ValueError", "passed": False})
    return results


def _write_integrity(out):
    entries = [{"path": str(path.relative_to(out)), "bytes": path.stat().st_size,
                "sha256": sha256_file(path)} for path in sorted(out.rglob("*"))
               if path.is_file() and path.name != "INTEGRITY.json"]
    value = {"version": BUNDLE_VERSION, "files": entries,
             "scope": "All bundle files except this integrity manifest; corruption detection, not a signature or product authentication."}
    write_json(out / "INTEGRITY.json", value)
    return value


def verify_bundle(bundle):
    root = Path(bundle).resolve()
    manifest_path = root / "INTEGRITY.json"
    manifest = read_json(manifest_path)
    if manifest.get("version") != BUNDLE_VERSION or not isinstance(manifest.get("files"), list):
        raise ValueError("Unsupported or malformed integrity manifest")
    declared = set()
    failures = []
    for row in manifest["files"]:
        if not isinstance(row, dict) or set(row) != {"path", "bytes", "sha256"}:
            raise ValueError("Malformed integrity entry")
        rel = row["path"]
        if not isinstance(rel, str) or rel in declared or Path(rel).is_absolute() or ".." in Path(rel).parts:
            raise ValueError("Unsafe or duplicate integrity path")
        declared.add(rel)
        path = root / rel
        if path.is_symlink() or root not in path.resolve().parents:
            raise ValueError("Integrity path escapes the bundle")
        if not path.is_file() or path.stat().st_size != row["bytes"] or sha256_file(path) != row["sha256"]:
            failures.append(rel)
    actual = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and p != manifest_path}
    if actual != declared:
        failures.extend(sorted(actual ^ declared))
    return {"passed": not failures, "files_checked": len(declared), "failures": sorted(set(failures))}


def build_bundle(out_dir):
    out = Path(out_dir).resolve()
    if out.exists():
        raise ValueError("Output already exists; use a fresh directory to preserve frozen evidence")
    out.mkdir(parents=True, mode=0o700)
    cases = definitions()
    ids = [c["case_id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate case IDs")
    semantic_signatures = [digest({"scenario": c["scenario"], "modules": c["recipe"]["modules"],
                                   "parameters": c["recipe"]["parameters"]}) for c in cases]
    if len(set(semantic_signatures)) != len(cases):
        raise ValueError("Cosmetic duplicate case configuration")

    instances, contexts, runs, registry, checks = {}, {}, [], [], []
    # Review-candidate output is separated and is not included in run suites.
    for case in cases:
        iid = case["case_id"]
        instance = compile_recipe(case["recipe"], case["seed"])
        regenerated = compile_recipe(deepcopy(case["recipe"]), case["seed"])
        errors = validate_instance(instance)
        passed = not errors and canonical_json(instance) == canonical_json(regenerated)
        comparisons = []
        for field, expected in case["expected"].items():
            actual = _get(instance, field)
            comparisons.append({"field": field, "expected": expected, "actual": actual, "passed": actual == expected})
        passed = passed and all(c["passed"] for c in comparisons)
        if not passed:
            raise AssertionError(f"Case {iid} contradicts its authored contract: {errors}; {comparisons}")
        folder = out / ("review_candidates/instances" if case["split"] == "review_candidate" else "instances")
        files = export_instance(instance, folder)
        for path in files.values():
            write_json(path, read_json(path))
        instances[iid] = instance
        record = {**deepcopy(case), "instance_id": instance["id"], "task_id": instance["world"]["task_id"],
                  "manifest": instance["manifest"],
                  "files": {k: str(Path(v).relative_to(out)) for k, v in files.items()},
                  "human_review": {"status": "pending", "reviewer": None, "reviewed_at": None},
                  "automated_contract_check": "passed", "candidate_executed": False}
        checks.append({"case_id": iid, "regenerated_bytes_equal": True, "expected_field_checks": comparisons, "passed": True})
        if case["split"] == "development":
            context, execution, grade = evaluate_instance(instance)
            if execution["outcome"] != case["expected"]["gold.outcome"] or not grade["passed"]:
                raise AssertionError(f"Reference disagrees with authored case {iid}: {grade}")
            contexts[iid] = context
            runs.append({"case_id": iid, "instance_id": instance["id"], "context": context,
                         "execution": execution, "grade": grade, "run_kind": "framework_verification"})
            record["candidate_executed"] = True
        registry.append(record)

    dev_public = {i["manifest"]["public_sha256"] for c, i in instances.items() if not c.startswith("R")}
    review_public = {i["manifest"]["public_sha256"] for c, i in instances.items() if c.startswith("R")}
    if dev_public & review_public:
        raise AssertionError("A public input straddles development and review-candidate partitions")
    relation_checks = []
    for relation in RELATIONS:
        left, right = relation["left"], relation["right"]
        if relation["kind"] == "public_equal":
            passed = instances[left]["world"] == instances[right]["world"] and instances[left]["id"] != instances[right]["id"] and contexts[left] == contexts[right]
        elif relation["kind"] == "context_equal":
            passed = contexts[left] == contexts[right]
        else:
            passed = "18:30" not in contexts[left]["candidate_times"] and "18:30" in contexts[right]["candidate_times"] and contexts[right]["withdrawn_times"] == []
        relation_checks.append({**relation, "passed": passed})
    rejected = _rejected_recipes()
    if not all(c["passed"] for c in relation_checks + rejected):
        raise AssertionError("Metamorphic or invalid-composition contract failed")

    suites = {}
    for domain, scene_ids in (("rescheduling", ("dinner", "meeting")), ("expense", ("expense",))):
        selected = [instances[c["case_id"]] for c in cases if c["split"] == "development" and c["scenario"] in scene_ids]
        policy = evaluation_policy(selected)
        suite = {"id": "phase1-" + domain, "version": CASESET_VERSION + "-" + digest(policy)[:8],
                 "split": "development", "kind": "synthetic_development",
                 "evaluation": policy, "instance_ids": [i["id"] for i in selected],
                 "scenarios": sorted({i["recipe"]["scenario"] for i in selected}),
                 "note": "Public synthetic development suite; no human review or real Totem measurement is implied."}
        path = out / "suites" / (domain + ".json")
        write_json(path, suite)
        suites[domain] = str(path.relative_to(out))

    forms = []
    for row in registry:
        forms.append({"case_id": row["case_id"], "instance_id": row["instance_id"], "public_sha256": row["manifest"]["public_sha256"],
                      "public_file": row["files"]["public"], "status": "pending", "reviewer_identity": None,
                      "reviewed_at": None, "authored_without_gold_access": None, "proposed_context": None,
                      "source_evidence_notes": None, "expected_legal_outcomes": None,
                      "gold_disagreements": None, "second_reviewer": None, "adjudication": None})
    write_json(out / "review" / "human_review_forms.json", forms)
    write_json(out / "review" / "review_status.json", {"status": "pending", "human_reviewed": 0, "required": len(cases),
               "instructions": "First construct Context using only public_file, without evaluator/gold access; then a separate reviewer compares the result to private expected values and adjudicates disagreements. An AI check is not human review."})
    write_json(out / "case_registry.json", registry)
    write_json(out / "authored_expectations.json", [{"case_id": c["case_id"], "expected": c["expected"], "origin": c["expectation_origin"]} for c in cases])
    write_json(out / "reference_checks.json", runs)
    write_json(out / "contract_checks.json", checks)
    write_json(out / "metamorphic_checks.json", relation_checks)
    write_json(out / "rejected_compositions.json", rejected)
    coverage = _coverage(cases)
    write_json(out / "coverage.json", coverage)
    _csv(out / "coverage.csv", [{"case_id": c["case_id"], "scenario": c["scenario"], "split": c["split"],
             "modules": ";".join(c["recipe"]["modules"]), "expected_outcome": c["expected"]["gold.outcome"],
             "human_review": "pending", "reference_executed": c["split"] == "development"} for c in cases],
         ["case_id", "scenario", "split", "modules", "expected_outcome", "human_review", "reference_executed"])
    lock = {"baseline_commit": BASELINE_COMMIT, "engine_version": __version__, "bundle_version": BUNDLE_VERSION,
            "case_matrix_version": CASESET_VERSION, "case_matrix_sha256": digest(cases),
            "python_version": platform.python_version(), "python_implementation": platform.python_implementation(),
            "platform": platform.system(), "dependencies": "Python standard library only", "network_required": False,
            "generators": sorted({i["manifest"]["generator_version"] for i in instances.values()}),
            "evaluation_policies": {domain: read_json(out / path)["evaluation"] for domain, path in suites.items()}}
    write_json(out / "environment.lock.json", lock)
    summary = {"case_matrix_version": CASESET_VERSION, "cases_total": len(cases),
               "development_cases": len(runs), "review_candidate_cases": len(cases) - len(runs),
               "distinct_semantic_configurations": len(set(semantic_signatures)),
               "unique_public_inputs_development": len(dev_public), "unique_public_inputs_review": len(review_public),
               "cross_split_public_overlap": 0, "human_reviewed_cases": 0, "real_totem_runs": 0,
               "reference_passed": sum(r["grade"]["passed"] for r in runs),
               "metamorphic_checks_passed": len(relation_checks), "invalid_compositions_rejected": len(rejected),
               "suites": suites, "counts_by_scenario": dict(Counter(c["scenario"] for c in cases)),
               "gate_status": {"G0": "engineering_assets_ready_pending_team_acceptance",
                               "G1": "blocked_on_independent_human_review_and_independent_materials",
                               "G2": "blocked_on_real_totem_and_fair_ABC_inputs"},
               "limitations": ["Synthetic authored configurations are not independent natural-language samples.",
                               "The review partition is reserved for independent review, not a secret or human-validated held-out benchmark.",
                               "The current engine validates records by regenerating authored recipes; independent raw worlds require a separately versioned provider.",
                               "Context and Task scores remain separate from business completion."]}
    write_json(out / "summary.json", summary)
    (out / "README.txt").write_text(
        "Totem phase-one maintainer evidence bundle\n\n"
        "Only instances/public/ and review_candidates/instances/public/ contain candidate inputs.\n"
        "All other paths are maintainer/reviewer artifacts and may contain gold, private environment, or task mappings.\n"
        "Do not give the full bundle to a candidate. File permissions are not a hostile-code sandbox.\n"
        "36 development cases were executed by the rule reference; 12 review candidates were not executed.\n"
        "Human review and real Totem evaluation remain pending; no product performance conclusion is made.\n"
        "Rebuild: python -m totem_bench.phase1 build --out NEW_DIRECTORY\n"
        "Verify: python -m totem_bench.phase1 verify --bundle THIS_DIRECTORY\n",
        encoding="utf-8")
    _write_integrity(out)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--out", required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("--bundle", required=True)
    args = parser.parse_args(argv)
    try:
        value = build_bundle(args.out) if args.command == "build" else verify_bundle(args.bundle)
    except (ValueError, AssertionError, OSError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0 if value.get("passed", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
