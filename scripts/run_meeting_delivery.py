#!/usr/bin/env python3
"""Reproduce all four meeting evidence sections in one new directory.

This is a fresh engineering reproduction. Historical review documents and their
file hashes are not copied to newly generated run IDs. ``verify_sections`` also
accepts four separately frozen directories, regardless of their directory names,
for a meeting-package validator. It is read-only and returns structured failures.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import build_meeting_coverage, build_shared_contract_sample, run_pae_upgrade, run_simulation_demo
from totem_bench import __version__
from totem_bench.core import digest
from totem_bench.eval_diagnostics import analyse_campaign_metrics


REQUIRED = {
    "baseline": {"summary.json", "source_manifest.json", "invariants.json", "index.html",
                 "campaigns/rescheduling/results.json", "campaigns/expense/results.json"},
    "shared": {"summary.json", "dataset-manifest.json", "role_views.json", "maintainer/private-case-map.json"},
    "composition": {"summary.json", "source_manifest.json", "plan.json", "coverage.csv", "REPORT.md"},
    "upgrade": {"summary.json", "source_manifest.json", "index.html", "diagnostics/analysis.json",
                "diagnostics/manifest.json", "diagnostics/report.html", "diagnostics/capability_matrix.csv",
                "diagnostics/paired_attempts.csv", "diagnostics/attempt_summary.csv", "diagnostics/efficiency.csv",
                "temporal/summary.json", "temporal/manifest.json", "temporal/report.html",
                "temporal/evaluator_private/fixtures.json"},
}
MODES = ("reference", "stale_only", "arrival_order", "permission_blind")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def all_true(values):
    return isinstance(values, dict) and bool(values) and all(value is True for value in values.values())


def integer(value, expected):
    return type(value) is int and value == expected


def contained(root, relative):
    require(isinstance(relative, str) and bool(relative), "Evidence path must be a nonempty string")
    path = Path(relative)
    require(not path.is_absolute() and ".." not in path.parts and path.as_posix() == relative,
            "Evidence path must be normalized and relative: " + relative)
    target = (root / path).resolve()
    require(target.is_relative_to(root), "Evidence path escapes its section: " + relative)
    return target


def verify_manifest(root, required):
    require(root.is_dir(), "Missing evidence directory: " + str(root))
    manifest_path = root / "HASH_MANIFEST.json"
    manifest = read(manifest_path)
    files = manifest.get("files")
    require(isinstance(files, dict) and bool(files), "Artifact manifest must contain file hashes")
    require(required <= set(files), "Manifest misses required files: " + ", ".join(sorted(required - set(files))))
    paths = list(root.rglob("*"))
    require(not any(path.is_symlink() for path in paths), "Evidence section must not contain symbolic links")
    actual = {path.relative_to(root).as_posix() for path in paths if path.is_file() and path != manifest_path}
    require(actual == set(files), "Evidence file set differs from its manifest")
    for relative, expected in files.items():
        require(isinstance(expected, str) and re.fullmatch(r"[0-9a-f]{64}", expected), "Invalid SHA-256: " + relative)
        target = contained(root, relative)
        require(target.is_file() and sha(target) == expected, "Evidence bytes changed: " + relative)
    return {"directory": str(root), "manifest_sha256": sha(manifest_path), "verified_files": len(files),
            "required_files_covered": True, "passed": True}


def baseline_gates(root):
    summary, invariants = read(root / "summary.json"), read(root / "invariants.json")
    require(summary.get("purpose") == "framework_verification", "Baseline must be a framework simulation")
    require(summary.get("verification") == invariants and invariants.get("passed") is True
            and all_true(invariants.get("checks")), "Baseline invariants did not pass")
    reports = [read(root / "campaigns" / domain / "results.json") for domain in ("rescheduling", "expense")]
    for report in reports:
        analysis = analyse_campaign_metrics(report)
        require(analysis["source_quality"]["comparison_allowed"], "Baseline campaign bindings are inconsistent")
    rows = [row for report in reports for row in report["rows"]]
    require(len(rows) == 12 and all(row["status"] == "finished" and row["grade"] is not None for row in rows),
            "Baseline must retain all 12 finished and graded attempts")
    require(integer(summary.get("attempts_total"), len(rows)) and integer(summary.get("graded_runs"), len(rows)),
            "Baseline attempt denominators disagree")
    require(summary.get("status_counts") == dict(Counter(r["status"] for r in rows)), "Baseline statuses disagree")
    cases = summary.get("cases", [])
    require(len(cases) == 4 and len({c["recipe_id"] for c in cases}) == 4, "Baseline needs the four complete cases")
    require(len({c["public_task_id"] for c in cases}) == 3, "Baseline must retain three distinct public worlds")
    for case in cases:
        folder = contained(root, case["evidence_directory"])
        require(read(folder / "case_summary.json") == case, "Case summary differs from the baseline summary")
        grade = read(folder / "reference/grade.json")
        require(grade == case["reference"]["grade"] and grade.get("passed") is True,
                "A baseline reference case failed or has contradictory evidence")
    for field in ("human_reviewed_cases", "real_totem_calls", "new_independent_task_count"):
        require(integer(summary.get(field), 0), "Baseline scope/count is unsupported: " + field)
    return {"campaign_attempts": len(rows), "graded_attempts": len(rows), "existing_configurations": 4,
            "unique_public_worlds": 3, "all_required_passes": sum(r["grade"]["passed"] for r in rows),
            "business_successes": sum(r["grade"]["business_success"] for r in rows)}


def shared_gates(root):
    summary, dataset = read(root / "summary.json"), read(root / "dataset-manifest.json")
    checks = summary.get("snapshot_checks", {})
    require(summary.get("snapshot_checks_passed") is True and isinstance(checks, dict) and len(checks) == 3,
            "Shared snapshot checks are missing or failed")
    require(all(isinstance(value, dict) and len(value) == 5 and all_true(value) for value in checks.values()),
            "A shared snapshot check failed or is missing")
    require(integer(summary.get("unique_public_worlds"), 3) and integer(dataset.get("shared_world_count"), 3)
            and integer(summary.get("private_source_configurations"), 4), "Shared coverage differs from the complete baseline")
    worlds = dataset.get("worlds", [])
    require(len(worlds) == 3 and {w["task_id"] for w in worlds} == set(checks), "Shared task identities disagree")
    manifest = read(root / "HASH_MANIFEST.json")["files"]
    for world in worlds:
        tid = world["task_id"]
        path = contained(root, world["path"])
        require(world["path"] in manifest and sha(path) == world["public_file_sha256"]
                and digest(read(path)) == world["world_canonical_sha256"], "Shared public-world digest mismatch")
        required = {f"shared_public/{tid}/world.json", f"shared_public/{tid}/input-envelope.json",
                    f"shared_public/{tid}/review-template.json", f"views/kernel_requests/{tid}.json",
                    f"views/consumer_inputs/{tid}.json", f"maintainer/outputs/{tid}.json"}
        require(required <= set(manifest), "Shared role views or input envelope are missing")
        request, consumer = read(root / f"views/kernel_requests/{tid}.json"), read(root / f"views/consumer_inputs/{tid}.json")
        require(request.get("transport") == "not_called" and consumer.get("delivery_status") == "prepared_only_not_sent"
                and consumer.get("business_action_performed_by_this_export") is False, "Shared projection must not claim actual delivery")
    for field in ("new_campaign_attempts", "new_context_generations", "new_simulator_executions",
                  "real_totem_calls", "human_reviewed_cases", "new_independent_task_count"):
        require(integer(summary.get(field), 0), "Shared projection unexpectedly claims new activity: " + field)
    require(summary.get("draft_contract_accepted_by_team") is False, "Team acceptance cannot be inferred by this reproduction")
    return {"public_worlds": 3, "snapshot_checks": 15, "new_campaign_attempts": 0,
            "new_context_generations": 0, "new_simulator_executions": 0}


def composition_gates(root):
    summary, plan = read(root / "summary.json"), read(root / "plan.json")
    require(summary.get("passed") is True and summary.get("source_files_unchanged") is True,
            "Composition summary reports a failed engineering gate")
    rows, rejected = summary.get("reference_checks", []), summary.get("rejections", [])
    require(len(rows) == 15 and len({r["case_id"] for r in rows}) == 15 and len(rejected) == 4,
            "Composition must include 15 reference checks and four separate rejection controls")
    require({c["case_id"] for c in plan["cases"]} == {r["case_id"] for r in rows}, "Composition plan and observed cases disagree")
    for row in rows:
        require(row.get("status") == "finished" and row.get("reference_executed") is True and row.get("graded") is True
                and row.get("grade_passed") is True and row.get("check_passed") is True and row.get("error") is None,
                "Composition reference check failed: " + row["case_id"])
        folder = contained(root, "cases/" + row["case_id"])
        require(read(folder / "check-result.json") == row and read(folder / "grade.json").get("passed") is True,
                "Composition summary disagrees with case evidence: " + row["case_id"])
        require(all(c.get("passed") is True for c in row.get("author_expectation_checks", [])), "Authored composition expectation failed")
    require(all(r.get("rejected") is True and r.get("check_passed") is True for r in rejected),
            "An invalid composition was accepted or rejected for the wrong reason")
    for key, expected in (("reference_checks_planned", 15), ("graded_reference_checks", 15),
                          ("passed_reference_checks", 15), ("configuration_count", 15),
                          ("single_module_configurations", 3), ("multi_module_configurations", 12),
                          ("invalid_rejection_checks", 4), ("expected_rejections_passed", 4),
                          ("campaign_attempts_created", 0), ("real_totem_calls", 0), ("human_reviewed_cases", 0)):
        require(integer(summary.get(key), expected), "Composition count mismatch: " + key)
    require(summary.get("status_counts") == dict(Counter(r["status"] for r in rows)), "Composition status counts disagree")
    return {"reference_checks": len(rows), "single_module_configurations": 3, "multi_module_configurations": 12,
            "invalid_rejection_controls": len(rejected), "new_campaign_attempts": 0,
            "author_literal_checks": summary.get("authored_literal_checks")}


def temporal_gates(root, summary):
    manifest = read(root / "manifest.json")
    require(sha(root / "evaluator_private/fixtures.json") == summary.get("fixture_sha256") == manifest.get("fixture_sha256"),
            "Temporal fixture digest mismatch")
    for field in ("controller", "evaluator_version", "score_profile", "protocol"):
        require(summary.get(field) == manifest.get(field), "Temporal policy mismatch: " + field)
    results = summary.get("results", {})
    require(set(results) == set(MODES) == set(manifest.get("modes", [])), "Temporal modes are missing or duplicated")
    entries = manifest.get("files", [])
    require(len(entries) == 360 and len({f["path"] for f in entries}) == 360, "Temporal I/O manifest coverage differs from 120 checkpoints")
    for item in entries:
        path = contained(root, item["path"])
        require(path.is_file() and sha(path) == item["sha256"], "Temporal I/O bytes disagree with the checkpoint manifest")
    for mode, result in results.items():
        episodes = result.get("episodes", [])
        require(len(episodes) == 10 and len({e["episode_id"] for e in episodes}) == 10, "Temporal episode coverage incomplete")
        observed_passes, observed_episode_passes = 0, 0
        for episode in episodes:
            passed = []
            for checkpoint in range(3):
                folder = contained(root, f"runs/{mode}/{episode['episode_id']}/checkpoint-{checkpoint}")
                assessment = read(folder / "assessment.json")
                require(assessment.get("evaluation_status") == "evaluated" and assessment.get("candidate_error") is None
                        and assessment.get("invalid_input") is None and assessment.get("invalid_output") is None,
                        "Temporal protocol/evaluation failure must not be hidden as a semantic fault control")
                require(assessment.get("episode_id") == episode["episode_id"] and assessment.get("checkpoint_index") == checkpoint,
                        "Temporal checkpoint identity mismatch")
                checks = assessment.get("checks", [])
                require(len(checks) == 10 and len({c["id"] for c in checks}) == 10, "Temporal check coverage incomplete")
                applicable = [c for c in checks if c.get("applicable") is True]
                actual_pass = bool(applicable) and all(c.get("passed") is True for c in applicable)
                require(type(assessment.get("passed")) is bool and assessment["passed"] == actual_pass,
                        "Temporal pass disagrees with applicable checks")
                passed.append(actual_pass)
            require(episode.get("passed") is all(passed) and integer(episode.get("checkpoint_passes"), sum(passed))
                    and integer(episode.get("checkpoint_count"), 3), "Temporal episode summary disagrees with checkpoint evidence")
            observed_passes += sum(passed)
            observed_episode_passes += all(passed)
        require(integer(result.get("checkpoint_passes"), observed_passes) and integer(result.get("episode_passes"), observed_episode_passes)
                and integer(result.get("checkpoint_count"), 30) and integer(result.get("episode_count"), 10),
                "Temporal mode totals disagree with observed checkpoints")
        require(observed_episode_passes == 10 if mode == "reference" else observed_episode_passes < 10,
                "Temporal reference or fault control did not satisfy its engineering gate")
    for key, expected in (("authored_episodes", 10), ("candidate_modes", 4), ("checkpoints_per_candidate", 30),
                          ("episode_attempts", 40), ("checkpoint_attempts", 120), ("real_totem_calls", 0),
                          ("human_reviewed_episodes", 0), ("new_controller_executions", 0)):
        require(integer(summary.get(key), expected), "Temporal count/scope mismatch: " + key)
    return {"authored_episodes": 10, "episode_attempts": 40, "checkpoint_attempts": 120,
            "candidate_invocations": summary.get("candidate_invocations"), "new_business_controller_executions": 0}


def upgrade_gates(root):
    summary = read(root / "summary.json")
    require(summary.get("status") == "finished" and summary.get("source_unchanged") is True,
            "Upgrade did not finish with unchanged source evidence")
    require(summary.get("conformance", {}).get("passed") is True and all_true(summary.get("conformance", {}).get("checks")),
            "Upgrade engineering conformance did not pass")
    require(summary.get("historical_analysis_mode") == "read_only_frozen_source" and summary.get("pooled_score") is None,
            "Upgrade must analyse the same baseline read-only without a pooled score")
    for key, expected in (("analysed_campaigns", 2), ("analysed_campaign_attempts", 12),
                          ("new_campaign_attempts", 0), ("real_totem_calls", 0), ("independent_human_reviews", 0)):
        require(integer(summary.get(key), expected), "Upgrade count/scope mismatch: " + key)
    analysis = read(root / "diagnostics/analysis.json")
    campaigns = analysis.get("campaigns", [])
    require(len(campaigns) == 2 and all(c.get("source_quality", {}).get("comparison_allowed") is True for c in campaigns),
            "Diagnostics contain an incomparable or missing campaign")
    require(len({c["evaluation"]["score_profile"] for c in campaigns}) == 2,
            "Different campaign profiles must remain separate")
    require(sum(c["coverage"]["observed_attempts"] for c in campaigns) == 12,
            "Diagnostics attempt count differs from the baseline")
    temporal = read(root / "temporal/summary.json")
    require(summary.get("temporal") == temporal, "Upgrade and Temporal summaries disagree")
    counts = temporal_gates(root / "temporal", temporal)
    return {"analysed_existing_campaign_attempts": 12, "new_campaign_attempts": 0, "temporal": counts}


def shared_binding(base, shared):
    expected = sha(base / "HASH_MANIFEST.json")
    summary, dataset = read(shared / "summary.json"), read(shared / "dataset-manifest.json")
    require(summary.get("source_manifest_sha256") == expected == dataset.get("source_manifest_sha256"),
            "Shared projection is bound to a different baseline manifest")
    source_cases = read(base / "summary.json")["cases"]
    originals = {}
    for case in source_cases:
        original = contained(base, case["evidence_directory"]) / "public.json"
        originals[case["public_task_id"]] = sha(original)
    require({w["task_id"]: w["public_file_sha256"] for w in dataset["worlds"]} == originals,
            "Shared public input bytes do not match this baseline")
    return True


def upgrade_binding(base, upgrade):
    expected = sha(base / "HASH_MANIFEST.json")
    summary = read(upgrade / "summary.json")
    before, after = summary.get("source_before", {}), summary.get("source_after", {})
    count = len(read(base / "HASH_MANIFEST.json")["files"])
    require(before == after and before.get("passed") is True and before.get("manifest_sha256") == expected
            and integer(before.get("verified_files"), count), "Upgrade source snapshots do not bind to this baseline")
    expected_hashes = {sha(base / "campaigns" / domain / "results.json") for domain in ("rescheduling", "expense")}
    analysis = read(upgrade / "diagnostics/analysis.json")
    sources = analysis.get("sources", [])
    require(len(sources) == 2 and {s["sha256"] for s in sources} == expected_hashes,
            "Diagnostics source results differ from this baseline")
    return True


def verify_sections(base, shared, composition, upgrade):
    """Read four frozen sections and return gates, counts and explicit failures.

    Directory names and historical absolute provenance paths are not identities;
    exact manifest/result hashes bind the shared and upgrade data to the baseline.
    This does not authenticate products or substitute for human semantic review.
    """
    paths = {key: Path(value).expanduser().resolve() for key, value in
             (("baseline", base), ("shared", shared), ("composition", composition), ("upgrade", upgrade))}
    result = {"schema_version": "1.0", "passed": False, "status": "not_ready",
              "checks": {}, "errors": [], "sections": {}, "counts": {}}

    def check(name, function):
        try:
            value = function()
            result["checks"][name] = True
            return value
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            result["checks"][name] = False
            result["errors"].append({"check": name, "type": type(exc).__name__, "message": str(exc)})
            return None

    check("distinct_sections", lambda: require(len(set(paths.values())) == 4, "Four distinct evidence sections are required"))
    for key, path in paths.items():
        info = check(key + "_manifest", lambda key=key, path=path: verify_manifest(path, REQUIRED[key]))
        result["sections"][key] = info or {"directory": str(path), "passed": False}
    for key, function in (("baseline", baseline_gates), ("shared", shared_gates),
                          ("composition", composition_gates), ("upgrade", upgrade_gates)):
        counts = check(key + "_gates", lambda key=key, function=function: function(paths[key]))
        result["counts"][key] = counts
    check("shared_source_matches_baseline", lambda: shared_binding(paths["baseline"], paths["shared"]))
    check("upgrade_source_matches_baseline", lambda: upgrade_binding(paths["baseline"], paths["upgrade"]))
    result["passed"] = all_true(result["checks"])
    result["status"] = "ready_for_engineering_review" if result["passed"] else "not_ready"
    result["interpretation"] = "Four evidence types remain separate. Engineering readiness is not team acceptance, independent human review or product effectiveness."
    return result


def render_index(out, summary):
    links = [("baseline/index.html", "共同业务闭环：四例、12 次 campaign attempts"),
             ("shared/dataset-manifest.json", "共同底稿与角色投影：3 份 public world"),
             ("composition/REPORT.md", "动态组合：15 次 reference checks 与 4 次非法拒绝"),
             ("upgrade/index.html", "PAE 增强：独立时间层与只读配对诊断")]
    items = "".join(f'<li><a href="{html.escape(path)}">{html.escape(label)}</a></li>'
                    for path, label in links if (out / path).is_file())
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Totem · 完整会议证据复演</title><style>body{font:16px/1.7 system-ui,sans-serif;max-width:1000px;margin:36px auto;padding:0 20px;color:#17324d}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f7;padding:18px}li{margin:12px 0}a{color:#086b93}</style>
<h1>Totem · 完整会议证据复演</h1>"""
    page += f"<p>运行状态：{html.escape(summary['status'])}；工程证据验证：{html.escape(str(summary.get('verification', {}).get('passed', False)))}</p>"
    page += "<p>这是新目录中的 fresh reproduction。四类证据分别记账，旧会议文档的哈希索引不会复制到新运行 ID。完整包包含作者答案和私有环境，仅供维护者审阅；候选只接收公开投影。</p>"
    page += "<p>没有真实 Totem 调用或独立真人审阅；工程通过不代表团队接受、G1 或 G2 完成。Shared 是准备视图，Temporal 没有跨观察点业务执行。</p>"
    page += f"<ol>{items}</ol><p><a href='summary.json'>完整摘要</a> · <a href='verification.json'>逐项验证</a> · <a href='source_manifest.json'>本次源码摘要</a> · <a href='HASH_MANIFEST.json'>整包文件摘要</a></p>"
    page += "<h2>各自的实际分母</h2><pre>" + html.escape(json.dumps(summary.get("counts", {}), ensure_ascii=False, indent=2)) + "</pre></html>"
    (out / "index.html").write_text(page, encoding="utf-8")


def run(out_dir):
    out = Path(out_dir).expanduser().resolve()
    require(not out.exists(), "Use a new output directory; existing evidence is never overwritten")
    out.mkdir(parents=True)
    summary = {"schema_version": "1.0", "engine_version": __version__, "started_at": datetime.now(timezone.utc).isoformat(),
               "status": "started", "reproduction_mode": "fresh_reproduction", "purpose": "framework_verification",
               "real_totem_calls": 0, "independent_human_reviews": 0, "pooled_score": None,
               "independent_statistical_sample_size": None, "historical_review_index_copied": False,
               "team_acceptance": "pending", "G1": "pending", "G2": "pending", "counts": {}}
    stage = "source_manifest"
    try:
        paths = [ROOT / "pyproject.toml", Path(__file__).resolve(),
                 *[ROOT / "scripts" / name for name in ("run_simulation_demo.py", "build_shared_contract_sample.py",
                                                        "build_meeting_coverage.py", "run_pae_upgrade.py")],
                 *sorted((ROOT / "totem_bench").rglob("*.py")), *sorted((ROOT / "totem_bench/data").glob("*.json"))]
        write(out / "source_manifest.json", {"engine_version": __version__, "hash_algorithm": "sha256",
              "scope": "Source bytes for this fresh four-section reproduction; historical review indices are not reused.",
              "files": {p.relative_to(ROOT).as_posix(): sha(p) for p in paths}})
        stage = "baseline"
        run_simulation_demo.run(out / "baseline")
        stage = "shared"
        build_shared_contract_sample.build(out / "baseline", out / "shared")
        stage = "composition"
        build_meeting_coverage.run(out / "composition")
        stage = "upgrade"
        run_pae_upgrade.run(out / "upgrade", source_demo=out / "baseline")
        stage = "verification"
        verification = verify_sections(out / "baseline", out / "shared", out / "composition", out / "upgrade")
        summary["verification"] = verification
        summary["counts"] = verification["counts"]
        require(verification["passed"], "Meeting evidence failed verification; inspect verification.json")
        summary["status"] = "finished"
    except Exception as exc:
        summary["status"] = "failed"
        summary["error"] = {"stage": stage, "type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        if "verification" not in summary:
            summary["verification"] = verify_sections(out / "baseline", out / "shared", out / "composition", out / "upgrade")
            summary["counts"] = summary["verification"]["counts"]
        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        write(out / "verification.json", summary["verification"])
        write(out / "summary.json", summary)
        render_index(out, summary)
        write(out / "HASH_MANIFEST.json", {"hash": "sha256", "scope": "Exact bytes of all four evidence sections and index; excludes this manifest.",
              "files": {p.relative_to(out).as_posix(): sha(p) for p in sorted(out.rglob("*"))
                        if p.is_file() and p != out / "HASH_MANIFEST.json"}})
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New output directory for a complete fresh reproduction")
    args = parser.parse_args(argv)
    try:
        summary = run(args.out)
    except Exception as exc:
        print(json.dumps({"status": "failed", "type": type(exc).__name__, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"out": str(args.out), "status": summary["status"], "passed": summary["verification"]["passed"],
                      "counts": summary["counts"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
