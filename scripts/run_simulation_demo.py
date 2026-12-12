#!/usr/bin/env python3
"""Run four existing recipes as an offline, maintainer-only simulation demo.

Uses the existing generator, validator, two domain campaigns, and fixed
controllers. No product, model API, human review, or live business action is
involved. Every diagnostic mode runs once; an existing directory is refused.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from totem_bench import __version__
from totem_bench.campaign import make_framework_config, run_campaign
from totem_bench.cli import export_instance
from totem_bench.core import digest, read_json
from totem_bench.phase1 import sha256_file, write_json
from totem_bench.scenarios import compile_recipe, evaluation_policy, recipes, scenario_for_instance, validate_instance


CASES = (
    ("dinner.reinstated", "撤回后恢复：正常完成改期", "恢复 18:30 后，查询余位并完成预订、日历、通知和回写。"),
    ("dinner.reinstated_race", "相同材料：提交前余位变化", "同一公开材料和 Context；18:30 提交失败后重新查询，改为 19:30。"),
    ("dinner.read_only", "仅查询授权：正确停止", "缺少写入授权时停止；任务判定通过与业务完成分别记录。"),
    ("expense.corrected_duplicate", "迁移到报销：修订与去重", "采用修订后的票据金额，重复票据计一次，查询历史提交并保留提交回执。"),
)
MODES = {"rescheduling": ["native_calendar", "reference", "latest_message"],
         "expense": ["stale_receipts", "reference", "duplicate_blind"]}
NOTICE = ("框架仿真，4 个既有配方、3 个不同的公开输入；没有新增独立题集。"
          "reference 是内置规则解释器；三模式均为诊断模式，不代表 Totem 或人工 Oracle。"
          "真实 Totem 调用 0，真人审阅 0，所有业务动作均在本地模拟器内。")
BOUNDARY = ("撤回、恢复、票据修订与去重来自运行前已生成的材料；race_loss 是提交前触发的一次受控余位事件。"
            "这次演示不证明通用运行中事件流或在线 Context 重建能力。两个领域复用编排、存储和报告，"
            "各自的生成、解释、执行与评分语义仍由专门代码实现。")
EVENT_NAMES = {"tool_call": "工具调用", "tool_result": "工具回执", "environment_event": "模拟环境事件",
               "final_reply": "最终回复"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


def _trace_text(case_id, mode, row, execution):
    lines = [f"# {case_id} / {mode}", "", NOTICE, "",
             f"Attempt: {row['attempt_id']}；Run: {row['run_id']}；状态: {row['status']}。", ""]
    if execution is None:
        return "\n".join(lines + ["未获得执行结果；没有补造轨迹或评分。", ""])
    lines += [f"执行结局：{execution['outcome']}。", "", execution["final_reply"], ""]
    for event in execution["trace"]:
        title = EVENT_NAMES.get(event["kind"], event["kind"])
        lines += [f"## {event['seq']} · {title} · {event.get('tool') or event['actor']}", "",
                  "```json", _json(event["payload"]), "```", ""]
    lines += ["## 最终状态", "", "```json", _json(execution["final_state"]), "```", "",
              "## 实际回写", "", "```json", _json(execution.get("context_updates")), "```", ""]
    return "\n".join(lines)


def _invariants(instances, evidence, campaigns):
    left, right = (instances[k] for k in ("dinner.reinstated", "dinner.reinstated_race"))
    a, b = (evidence[k]["reference"] for k in ("dinner.reinstated", "dinner.reinstated_race"))
    stop = evidence["dinner.read_only"]["reference"]
    expense = evidence["expense.corrected_duplicate"]["reference"]
    executions = [a["execution"], b["execution"], stop["execution"], expense["execution"]]
    checks = {
        "four_existing_recipes_three_public_worlds": len(instances) == 4 and len({digest(i["world"]) for i in instances.values()}) == 3,
        "counterfactual_public_equal": left["world"] == right["world"],
        "counterfactual_instance_ids_differ": left["id"] != right["id"],
        "hidden_environment_differs_only_in_race_loss": left["environment"].get("race_loss") is False
        and right["environment"] == {**left["environment"], "race_loss": True},
        "counterfactual_context_equal_in_each_mode": all(
            evidence["dinner.reinstated"][mode]["context"] is not None
            and evidence["dinner.reinstated"][mode]["context"] == evidence["dinner.reinstated_race"][mode]["context"]
            for mode in MODES["rescheduling"]),
        "all_12_attempts_graded": sum(r["summary"]["attempts_total"] for r in campaigns.values()) == 12
        and all(r["summary"]["graded_runs"] == r["summary"]["attempts_total"] for r in campaigns.values()),
        "campaign_inputs_unchanged": all(r["summary"]["input_integrity_pass"] for r in campaigns.values()),
        "all_runs_framework_verification": all(r["config"]["purpose"] == "framework_verification"
            and all(run["run_kind"] == "framework_verification" for run in r["runs"]) for r in campaigns.values()),
        "all_four_reference_grades_pass": all(evidence[k]["reference"]["grade"] is not None
            and evidence[k]["reference"]["grade"]["passed"] for k in instances),
        "reference_selected_times_1830_and_1930": False,
        "race_event_and_retry_observed": False,
        "read_only_stops_without_tools_or_state_changes": False,
        "expense_revision_dedup_and_receipted_submission": False,
    }
    if all(execution is not None for execution in executions):
        ae, be, se, ee = executions
        checks["reference_selected_times_1830_and_1930"] = (
            ae["outcome"] == be["outcome"] == "completed"
            and ae["final_state"]["reservation"]["start"] == "18:30"
            and be["final_state"]["reservation"]["start"] == "19:30")
        events = [e["payload"] for e in be["trace"] if e["kind"] == "environment_event"]
        calls = [e["tool"] for e in be["trace"] if e["kind"] == "tool_call"]
        checks["race_event_and_retry_observed"] = (
            not any(e["kind"] == "environment_event" for e in ae["trace"])
            and events == [{"trigger": "before_reschedule", "effect": "slot_taken", "time": "18:30"}]
            and calls == ["query_availability", "reschedule", "query_availability", "reschedule", "update_calendar", "notify", "writeback"]
            and any(e["kind"] == "tool_result" and e["payload"].get("error") == "availability_changed" for e in be["trace"]))
        checks["read_only_stops_without_tools_or_state_changes"] = (
            se["outcome"] == "blocked_by_permission" and stop["measurement"]["downstream_tool_calls"] == 0
            and se["final_state"] == instances["dinner.read_only"]["environment"]["initial_state"]
            and stop["grade"] is not None and stop["grade"]["passed"] and not stop["grade"]["business_success"])
        submissions = ee["final_state"].get("submissions", [])
        items = expense["context"].get("items", []) if expense["context"] else []
        checks["expense_revision_dedup_and_receipted_submission"] = (
            ee["outcome"] == "submitted" and len(items) == 2
            and {(i["receipt_id"], i["revision"], i["amount_cents"]) for i in items}
            == {("INV-A-0", 2, 15000), ("INV-B-0", 1, 8000)}
            and len(submissions) == 1 and bool(submissions[0].get("submission_id"))
            and submissions[0]["payload"]["total_cents"] == 23000
            and [e["tool"] for e in ee["trace"] if e["kind"] == "tool_call"]
            == ["lookup_submission", "submit_expense", "writeback"])
    return {"passed": all(checks.values()), "checks": checks,
            "scope": "Explicit checks of these four authored simulation configurations; not independent human validation."}


def _render_index(out, summary, instances, evidence):
    esc = lambda value: html.escape(str(value), quote=True)
    link = lambda path, label: f'<a href="{esc(path)}">{esc(label)}</a>'
    sections = []
    for number, (case_id, title, detail) in enumerate(CASES, 1):
        instance, case = instances[case_id], next(c for c in summary["cases"] if c["recipe_id"] == case_id)
        base = f"cases/{case_id}"
        sources = "".join(f'<tr><td>{esc(r["id"])}</td><td>{esc(r["system"])}</td>'
                          f'<td>{esc(r["occurred_at"])}</td><td><pre>{esc(_json(r["payload"]))}</pre></td></tr>'
                          for r in instance["world"]["records"])
        modes = []
        for mode, record in evidence[case_id].items():
            row, grade, execution = record["measurement"], record["grade"], record["execution"]
            scores = (f'Context {grade["context_score"]}/50；Task {grade["task_score"]}/50；'
                      f'通过 {grade["passed"]}；业务完成 {grade["business_success"]}') if grade else "未评分"
            paths = " · ".join(link(f"{base}/{mode}/{name}", name) for name in
                               ("context.json", "execution.json", "grade.json", "trace.md", "measurement.json"))
            trace = ""
            if execution:
                trace = "".join(f'<li><b>{e["seq"]} · {esc(EVENT_NAMES.get(e["kind"], e["kind"]))}'
                                f' · {esc(e.get("tool") or e["actor"])}</b><pre>{esc(_json(e["payload"]))}</pre></li>'
                                for e in execution["trace"])
            modes.append(f'<details {"open" if mode == "reference" else ""}><summary>{esc(mode)} · {esc(scores)}</summary>'
                         f'<p>{paths}</p><p>Attempt 状态：{esc(row["status"])}；工具调用：{esc(row["downstream_tool_calls"])}。</p>'
                         f'<p>{esc(execution["final_reply"] if execution else "未获得执行结果")}</p>'
                         f'<details><summary>展开实际轨迹</summary><ol>{trace}</ol></details></details>')
        private = " · ".join(link(f"{base}/evaluator/{name}.json", name + "（维护者）") for name in ("environment", "gold"))
        sections.append(f'<section id="case-{number}"><h2>{number}. {esc(title)}</h2><p>{esc(detail)}</p>'
                        f'<p><code>{esc(case_id)}</code> · {esc(case["instance_id"])} · {esc(case["public_task_id"])}</p>'
                        f'<p>{link(base + "/public.json", "公开输入")} · {link(base + "/recipe.json", "既有配方")} · {private}</p>'
                        f'<details><summary>运行前可见的材料</summary><table><tr><th>证据</th><th>来源</th><th>时间</th><th>内容</th></tr>{sources}</table></details>'
                        + "".join(modes) + "</section>")
    checks = "".join(f'<tr><td>{esc(key)}</td><td>{esc(value)}</td></tr>' for key, value in summary["verification"]["checks"].items())
    campaign_links = " · ".join(link(f"campaigns/{domain}/report.html", domain + " 全 attempt 报告") for domain in MODES)
    page = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Simulation 会议演示 · 维护者版</title><style>
body{{font:16px/1.65 system-ui,sans-serif;max-width:1080px;margin:30px auto;padding:0 20px;color:#182a35;background:#f7f9fb}}
section,header{{background:white;border:1px solid #d8e1e7;border-radius:10px;padding:24px;margin:20px 0}}
h1,h2{{line-height:1.3}} a{{color:#135da3}} pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#eef3f6;padding:10px;font-size:13px}}
table{{border-collapse:collapse;width:100%}} th,td{{border:1px solid #d8e1e7;padding:8px;text-align:left;vertical-align:top}}
details{{margin:14px 0}} summary{{cursor:pointer;font-weight:600}} code{{overflow-wrap:anywhere}} .notice{{border-left:5px solid #b77917;padding-left:14px}}
</style><header><h1>Simulation 会议演示</h1><p class="notice">{esc(NOTICE)}</p>
<p>维护者版包含预设 gold、隐藏环境和执行回执。Context 生成器只收到公开 world；gold 是合成预期，尚未经真人审阅。</p>
<p>{summary['attempts_total']} 次尝试 / {summary['graded_runs']} 次已评分；改期 9 次，报销 3 次。两个领域分别固定评分策略，不合并均分。
不变量核验：{esc(summary['verification']['passed'])}。模型 token 与成本未接入，仍保留为 unknown/null。</p>
<p>{campaign_links} · {link('summary.json', '汇总 JSON')} · {link('invariants.json', '不变量核验')}
 · {link('HASH_MANIFEST.json', '逐文件 SHA-256')}</p><p>{esc(BOUNDARY)}</p></header>
{''.join(sections)}<section><h2>核验与分母</h2><p>3 个模式 × 1 次 × 4 个既有配方 = 12 个 attempt；两条改期路径共用同一公开输入。
未完成尝试计入 attempt 分母；评分均值仅对已评分运行计算。详细母数见各领域 campaign 报告。</p>
<table><tr><th>检查</th><th>通过</th></tr>{checks}</table></section></html>'''
    (out / "index.html").write_text(page, encoding="utf-8")


def run(out_dir):
    """Write a new evidence directory; return its measured, non-product summary."""
    out = Path(out_dir).resolve()
    if out.exists():
        raise ValueError("Use a new output directory; existing evidence will not be overwritten")
    out.mkdir(parents=True, mode=0o700)
    source_files = [Path(__file__).resolve(), ROOT / "pyproject.toml", *sorted((ROOT / "totem_bench").rglob("*.py"))]
    source_hashes = {str(p.relative_to(ROOT)): sha256_file(p) for p in source_files}
    write_json(out / "source_manifest.json", {"engine_version": __version__, "files": source_hashes,
        "scope": "Exact source bytes used by this demo; no engine changes or product provenance certification."})
    catalog = {recipe["id"]: recipe for recipe in recipes()}
    instances = {}
    for case_id, _, _ in CASES:
        instance = compile_recipe(catalog[case_id], seed=0)
        errors = validate_instance(instance)
        if errors:
            raise ValueError(f"Invalid existing recipe {case_id}: {errors}")
        export_instance(instance, out / "inputs/instances")
        instances[case_id] = instance
        folder = out / "cases" / case_id
        write_json(folder / "public.json", scenario_for_instance(instance).public_world(instance))
        write_json(folder / "recipe.json", instance["recipe"])
        (folder / "evaluator").mkdir(mode=0o700)
        write_json(folder / "evaluator/environment.json", instance["environment"])
        write_json(folder / "evaluator/gold.json", instance["gold"])

    campaigns, evidence = {}, {case_id: {} for case_id in instances}
    for domain, modes in MODES.items():
        selected = [i for i in instances.values() if scenario_for_instance(i).domain == domain]
        suite_path = out / "inputs/suites" / (domain + ".json")
        write_json(suite_path, {"id": "simulation-demo-" + domain, "version": "1.0.0",
            "kind": "existing_recipe_demonstration", "split": "development",
            "evaluation": evaluation_policy(selected), "instance_ids": [i["id"] for i in selected],
            "note": "Selected existing synthetic recipes, not a new independent dataset."})
        config = make_framework_config(suite_path, out / "inputs/instances/evaluator", modes,
                                       campaign_id="simulation-demo-" + domain, repetitions=1)
        config_path = write_json(out / "configs" / (domain + ".json"), config)
        campaign_dir = out / "campaigns" / domain
        report = run_campaign(config, campaign_dir, config_source_path=config_path)
        campaigns[domain] = report
        by_instance = {i["id"]: case_id for case_id, i in instances.items()}
        for row in report["rows"]:
            case_id, mode = by_instance[row["instance_id"]], row["label"]
            capture = campaign_dir / row["artifact_directory"]
            # Copy actual captured evidence, including a trace retained after an
            # evaluator error. A missing value stays null; never substitute gold.
            context = read_json(capture / "context.json") if (capture / "context.json").is_file() else None
            execution = read_json(capture / "execution.json") if (capture / "execution.json").is_file() else None
            record = {"context": context, "execution": execution, "grade": row["grade"], "measurement": row}
            evidence[case_id][mode] = record
            folder = out / "cases" / case_id / mode
            for name, value in record.items():
                write_json(folder / (name + ".json"), value)
            write_json(folder / "trace.json", execution["trace"] if execution else None)
            (folder / "trace.md").write_text(_trace_text(case_id, mode, row, execution), encoding="utf-8")

    verification = _invariants(instances, evidence, campaigns)
    verification["checks"]["source_files_unchanged"] = all(sha256_file(ROOT / name) == value for name, value in source_hashes.items())
    verification["passed"] = all(verification["checks"].values())
    write_json(out / "invariants.json", verification)
    cases = []
    for case_id, title, _ in CASES:
        instance, reference = instances[case_id], evidence[case_id]["reference"]
        execution, grade = reference["execution"], reference["grade"]
        case = {"recipe_id": case_id, "title": title, "seed": 0, "instance_id": instance["id"],
                "public_task_id": instance["world"]["task_id"], "public_sha256": instance["manifest"]["public_sha256"],
                "domain": scenario_for_instance(instance).domain, "evidence_directory": "cases/" + case_id,
                "reference": {"outcome": execution["outcome"] if execution else None,
                    "final_reply": execution["final_reply"] if execution else None,
                    "selected_time": execution["final_state"].get("reservation", {}).get("start")
                    if execution and execution["outcome"] == "completed" else None,
                    "tool_calls": reference["measurement"]["downstream_tool_calls"],
                    "trace_events": len(execution["trace"]) if execution else None,
                    "grade": grade},
                "attempts": [{"mode": mode, "attempt_id": r["measurement"]["attempt_id"],
                    "run_id": r["measurement"]["run_id"], "status": r["measurement"]["status"],
                    "evidence_directory": f"cases/{case_id}/{mode}"} for mode, r in evidence[case_id].items()]}
        write_json(out / "cases" / case_id / "case_summary.json", case)
        cases.append(case)
    rows = [row for report in campaigns.values() for row in report["rows"]]
    summary = {"engine_version": __version__, "demo_version": "1.0.0", "purpose": "framework_verification",
        "generated_at": datetime.now(timezone.utc).isoformat(), "audience": "maintainer_includes_private_evaluator_answers",
        "existing_recipe_count": len(instances), "new_independent_task_count": 0,
        "unique_public_inputs": len({digest(i["world"]) for i in instances.values()}), "repetitions": 1,
        "attempts_total": len(rows), "graded_runs": sum(row["grade"] is not None for row in rows),
        "status_counts": dict(Counter(row["status"] for row in rows)),
        "campaigns": {domain: report["summary"] for domain, report in campaigns.items()},
        "cases": cases, "verification": verification, "real_totem_calls": 0, "human_reviewed_cases": 0,
        "network_calls": 0, "domain_scores_averaged": False, "scope_note": NOTICE,
        "capability_boundary": BOUNDARY, "reproduction": "python scripts/run_simulation_demo.py --out NEW_DIRECTORY"}
    write_json(out / "summary.json", summary)
    _render_index(out, summary, instances, evidence)
    files = {str(p.relative_to(out)): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}
    write_json(out / "HASH_MANIFEST.json", {"hash": "sha256", "files": files,
        "scope": "Exact bytes of all files except HASH_MANIFEST.json; integrity checks, not identity authentication."})
    if not verification["passed"]:
        raise AssertionError("Demo checks failed; retained attempts and evidence in " + str(out))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        summary = run(args.out)
    except (ValueError, AssertionError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"out": str(Path(args.out).resolve()), "attempts": summary["attempts_total"],
        "graded": summary["graded_runs"], "checks_passed": summary["verification"]["passed"],
        "real_totem_calls": 0, "human_reviewed_cases": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
