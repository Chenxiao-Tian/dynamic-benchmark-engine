#!/usr/bin/env python3
"""Reproduce the phase-one engineering delivery without any remote/model calls.

This command deliberately leaves human-review and real-product gates open.
It creates a maintainer-only output directory, never overwrites prior evidence,
and keeps all attempts (including a dedicated failure-accounting drill).
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from totem_bench import __version__
from totem_bench.analysis import analyse_campaign
from totem_bench.calibration import run_calibration
from totem_bench.campaign import make_framework_config, run_campaign
from totem_bench.core import read_json
from totem_bench.phase1 import BASELINE_COMMIT, build_bundle, sha256_file, verify_bundle, write_json


def _stage(name, detail):
    print(json.dumps({"stage": name, **detail}, ensure_ascii=False), flush=True)


def _combination_check(filename):
    spec = importlib.util.spec_from_file_location("phase1_" + filename, ROOT / "scripts" / (filename + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.verify()


def run(out_dir, *, baseline_revision=BASELINE_COMMIT, exhaustive=True):
    out = Path(out_dir).resolve()
    if out.exists():
        raise ValueError("Use a new output directory; existing evidence will not be overwritten")
    out.mkdir(parents=True, mode=0o700)
    source = {str(p.relative_to(ROOT)): sha256_file(p)
              for p in sorted(ROOT.rglob("*.py"))
              if p.relative_to(ROOT).parts[0] in {"totem_bench", "scripts", "tests"}}
    source["pyproject.toml"] = sha256_file(ROOT / "pyproject.toml")
    write_json(out / "source_manifest.json", {"engine_version": __version__, "files": source,
                                              "scope": "Python source, scripts, tests, and package configuration at start of run"})
    baseline = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False)
    write_json(out / "execution_metadata.json", {
        "engine_version": __version__, "started_at": datetime.now(timezone.utc).isoformat(),
        "checkout_head": baseline.stdout.strip() if baseline.returncode == 0 else None,
        "baseline_revision": baseline_revision, "interpreter": sys.executable,
        "source_manifest_is_authoritative_for_worktree_bytes": True,
        "network_calls": 0, "real_totem_calls": 0, "human_review_completed": False})

    frozen = build_bundle(out / "frozen")
    if not verify_bundle(out / "frozen")["passed"]:
        raise AssertionError("Frozen bundle integrity failure")
    _stage("frozen", {k: frozen[k] for k in ("development_cases", "review_candidate_cases", "reference_passed")})

    calibration = run_calibration(out / "calibration", baseline_revision=baseline_revision)
    if not calibration["all_expectations_met"]:
        raise AssertionError("A predeclared calibration expectation failed")
    _stage("calibration", {"matched": calibration["matched_count"], "total": calibration["control_count"]})

    campaigns = {}
    for domain, modes in (("rescheduling", ["native_calendar", "reference", "latest_message"]),
                          ("expense", ["stale_receipts", "reference", "duplicate_blind"])):
        config = make_framework_config(out / "frozen/suites" / (domain + ".json"),
                                       out / "frozen/instances/evaluator", modes,
                                       campaign_id="phase1-" + domain + "-diagnostics", repetitions=2)
        config_path = out / "configs" / (domain + ".json")
        write_json(config_path, config)
        result = run_campaign(config, out / "campaigns" / domain, config_source_path=config_path)
        if not result["summary"]["input_integrity_pass"] or result["summary"]["graded_runs"] != result["summary"]["attempts_total"]:
            raise AssertionError("Framework campaign lost an evaluation or changed frozen inputs")
        campaigns[domain] = result["summary"]
        analysis = analyse_campaign(result, artifact_root=out / "campaigns" / domain)
        write_json(out / "analysis" / (domain + ".json"), analysis)
        campaigns[domain]["repeat_consistency"] = analysis["repeat_consistency"]
        campaigns[domain]["observation_categories"] = analysis["observation_categories"]
        _stage(domain, {"attempts": result["summary"]["attempts_total"], "graded": result["summary"]["graded_runs"]})

    # Use two rescheduling instances with a single pinned policy for error audit.
    suite = read_json(out / "frozen/suites/rescheduling.json")
    suite.update(id="phase1-failure-accounting", instance_ids=suite["instance_ids"][:2])
    fault_suite = out / "fault-inputs/suite.json"
    write_json(fault_suite, suite)
    script = out / "fault-inputs/negative_adapter.py"
    script.write_text("import sys,time\nmode=sys.argv[1]\n"
                      "if mode=='invalid': print('null')\n"
                      "elif mode=='timeout': time.sleep(1)\n"
                      "else: print('deliberate engineering failure',file=sys.stderr); sys.exit(7)\n", encoding="utf-8")
    config = make_framework_config(fault_suite, out / "frozen/instances/evaluator",
                                   ["native_calendar", "reference", "latest_message"], campaign_id="phase1-failure-accounting")
    config["controls"]["adapter_timeout_seconds"] = 0.15
    for arm, mode in zip(config["arms"], ("invalid", "timeout", "crash")):
        arm["label"] = "injected_" + mode
        arm["source"] = {"kind": "adapter", "command": shlex.join([sys.executable, str(script), mode]),
                         "protocol": "context_v1", "artifacts": {str(script): sha256_file(script)}}
    fault_config = out / "configs/failure-accounting.json"
    write_json(fault_config, config)
    faults = run_campaign(config, out / "campaigns/failure-accounting", config_source_path=fault_config)["summary"]
    wanted = {"invalid_output": 2, "adapter_timeout": 2, "adapter_error": 2}
    if faults["attempts_total"] != 6 or faults["graded_runs"] != 0 or faults["status_counts"] != wanted:
        raise AssertionError("Failure accounting differs from the declared six outcomes")
    _stage("failure_accounting", {"attempts": 6, "graded": 0, "statuses": faults["status_counts"]})

    combinations = {}
    if exhaustive:
        for domain, script_name in (("rescheduling", "verify_combinations"), ("expense", "verify_expense_combinations")):
            result = _combination_check(script_name)
            write_json(out / "combinations" / (domain + ".json"), result)
            if not result["passed"]:
                raise AssertionError("Exhaustive catalog-order combination check failed: " + domain)
            combinations[domain] = {"counts": result["counts"], "passed": result["passed"]}
            _stage("combinations_" + domain, combinations[domain])

    source_after = {name: sha256_file(ROOT / name) for name in source}
    if source != source_after:
        raise AssertionError("Source files changed while collecting evidence; rerun from stable sources")
    summary = {
        "engine_version": __version__, "scope": "engineering_delivery_not_real_product_evaluation",
        "frozen": frozen, "calibration": {k: calibration[k] for k in ("control_count", "matched_count", "all_expectations_met", "by_domain")},
        "campaigns": campaigns, "failure_accounting": faults, "combinations": combinations,
        "ordinary_campaign_attempts": sum(c["attempts_total"] for c in campaigns.values()),
        "all_campaign_attempts_including_injected_failures": sum(c["attempts_total"] for c in campaigns.values()) + faults["attempts_total"],
        "real_totem_calls": 0, "human_reviewed_cases": 0, "gate_status": frozen["gate_status"],
        "reproduction": "python scripts/run_phase1.py --out NEW_DIRECTORY",
        "interpretation": "Repetitions and semantic configurations are not independent statistical samples. Failure drill is reported separately from ordinary diagnostics. There is no claim of Totem lift or absolute product accuracy."}
    write_json(out / "summary.json", summary)
    files = {str(p.relative_to(out)): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}
    write_json(out / "PACKAGE_MANIFEST.json", {"hash": "sha256", "scope": "Exact bytes of every file except PACKAGE_MANIFEST.json", "files": files})
    _stage("complete", {"all_attempts": summary["all_campaign_attempts_including_injected_failures"],
                        "real_totem_calls": 0, "human_reviewed_cases": 0, "out": str(out)})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--skip-exhaustive", action="store_true", help="For quick local reproduction only; release evidence uses the default exhaustive checks")
    parser.add_argument("--baseline-revision", default=BASELINE_COMMIT)
    args = parser.parse_args(argv)
    try:
        run(args.out, baseline_revision=args.baseline_revision, exhaustive=not args.skip_exhaustive)
    except (ValueError, AssertionError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
