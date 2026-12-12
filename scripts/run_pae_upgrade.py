#!/usr/bin/env python3
"""Reproduce the PAE-informed Context extension and separate diagnostics.

Without --source-demo this first produces a fresh four-case simulation. With an
existing source, its artifact manifest is verified before and after read-only
analysis; no historical run is rewritten. Temporal episodes have a separate
protocol/profile and never enter the historical 50+50 score.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from totem_bench import __version__
from totem_bench.eval_diagnostics import write_analysis_bundle
from totem_bench.temporal_eval import run_temporal


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2,
                                    allow_nan=False) + "\n", encoding="utf-8")


def verify_source(source):
    source = Path(source).resolve()
    manifest_path = source / "HASH_MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Source artifact manifest has no file hashes")
    required = {"summary.json", "source_manifest.json",
                "campaigns/rescheduling/results.json", "campaigns/expense/results.json"}
    if not required <= set(files):
        raise ValueError("Source manifest does not cover every required analysis input")
    actual = {str(p.relative_to(source)) for p in source.rglob("*")
              if p.is_file() and p != manifest_path}
    if actual != set(files):
        raise ValueError("Source file set differs from its frozen artifact manifest")
    for relative, expected in files.items():
        candidate = (source / relative).resolve()
        if not candidate.is_relative_to(source) or not candidate.is_file():
            raise ValueError(f"Invalid source manifest path: {relative}")
        if sha(candidate) != expected:
            raise ValueError(f"Source artifact changed: {relative}")
    return {"source": str(source), "manifest_sha256": sha(manifest_path),
            "verified_files": len(files), "passed": True}


def render_index(out, summary):
    esc = lambda value: html.escape(str(value), quote=True)
    status = summary["status"]
    links = [("summary.json", "本轮分母与运行状态"),
             ("source_manifest.json", "本轮代码与数据摘要"),
             ("HASH_MANIFEST.json", "本包文件摘要")]
    if (out / "diagnostics/report.html").is_file():
        links.append(("diagnostics/report.html", "两领域分别查看能力、配对与缺失"))
    if (out / "temporal/summary.json").is_file():
        links.append(("temporal/summary.json", "多时点 Context 汇总"))
    for filename in ("report.html", "index.html"):
        if (out / "temporal" / filename).is_file():
            links.append(("temporal/" + filename, "多时点 Context 逐项证据"))
            break
    if (out / "baseline/index.html").is_file():
        links.append(("baseline/index.html", "本次新生成的四例模拟基线"))
    items = "".join(f'<li><a href="{esc(path)}">{esc(label)}</a></li>' for path, label in links)
    content = f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Totem · PAE 参考增强证据</title><style>
body{{font:16px/1.7 system-ui,sans-serif;max-width:960px;margin:36px auto;padding:0 20px;color:#172c3a}}
pre{{background:#eef3f6;padding:18px;white-space:pre-wrap;overflow-wrap:anywhere}} a{{color:#145ca0}}
.note{{border-left:4px solid #a46b17;padding-left:16px}}</style>
<h1>Totem Benchmark &amp; Eval · PAE 参考增强</h1>
<p>运行状态：{esc(status)}。Engine {esc(__version__)}；新增 Context 时间检查和只读诊断，各自独立版本。</p>
<p class="note">本包是维护者证据，包含作者预期、诊断控制和候选记忆。
内置规则结果不代表真实 Totem 成绩。检查点、情境、campaign attempts 分开计数；人工审阅与真实产品调用为零。
运行器只在预设观察点调用 Context，不测后台主动性、通用自然语言推理或跨轮业务交易。</p>
<ul>{items}</ul><h2>范围及分母</h2><pre>{esc(json.dumps(summary, ensure_ascii=False, indent=2))}</pre></html>'''
    (out / "index.html").write_text(content, encoding="utf-8")


def run(out_dir, source_demo=None):
    out = Path(out_dir).expanduser().resolve()
    if source_demo is not None:
        frozen_source = Path(source_demo).expanduser().resolve()
        if out.is_relative_to(frozen_source):
            raise ValueError("Output must be outside the existing frozen source directory")
    if out.exists():
        raise ValueError("Use a new output directory; existing evidence is never overwritten")
    out.mkdir(parents=True)
    summary = {"schema_version": "1.0", "engine_version": __version__,
               "started_at": datetime.now(timezone.utc).isoformat(), "status": "started",
               "purpose": "framework_verification", "real_totem_calls": 0,
               "independent_human_reviews": 0, "pooled_score": None,
               "scope": "Authored synthetic diagnostics; not a product leaderboard or G1/G2 acceptance."}
    source = None
    try:
        paths = [ROOT / "pyproject.toml", Path(__file__).resolve(),
                 *sorted((ROOT / "totem_bench").rglob("*.py")),
                 *sorted((ROOT / "totem_bench" / "data").glob("*.json"))]
        write(out / "source_manifest.json", {"engine_version": __version__,
              "hash_algorithm": "sha256", "scope": "Exact source bytes for this additive run; historical inputs retain their original engine versions.",
              "files": {str(p.relative_to(ROOT)): sha(p) for p in paths}})
        if source_demo is None:
            from scripts.run_simulation_demo import run as make_demo
            source = out / "baseline"
            make_demo(source)
            summary["historical_analysis_mode"] = "fresh_reproduction"
        else:
            source = Path(source_demo).expanduser().resolve()
            summary["historical_analysis_mode"] = "read_only_frozen_source"
        before = verify_source(source)
        summary["source_before"] = before
        reports = [source / "campaigns" / domain / "results.json"
                   for domain in ("rescheduling", "expense")]
        diagnostics = write_analysis_bundle(reports, out / "diagnostics")
        summary["analysed_campaigns"] = len(diagnostics["campaigns"])
        summary["analysed_campaign_attempts"] = sum(c["coverage"]["observed_attempts"]
                                                     for c in diagnostics["campaigns"])
        summary["new_campaign_attempts"] = (summary["analysed_campaign_attempts"]
                                               if source_demo is None else 0)
        temporal = run_temporal(out / "temporal")
        summary["temporal"] = temporal
        conformance = {
            "historical_bindings_consistent": all(
                c["source_quality"]["comparison_allowed"] for c in diagnostics["campaigns"]),
            "reference_temporal_episodes_pass": (
                temporal["results"]["reference"]["episode_passes"] == temporal["authored_episodes"]),
            "reference_temporal_checkpoints_pass": (
                temporal["results"]["reference"]["checkpoint_passes"] == temporal["checkpoints_per_candidate"]),
            "each_fault_control_exposes_an_error": all(
                temporal["results"][mode]["episode_passes"] < temporal["authored_episodes"]
                for mode in ("stale_only", "arrival_order", "permission_blind")),
        }
        summary["conformance"] = {"checks": conformance, "passed": all(conformance.values()),
                                  "scope": "Authored positive/negative engineering controls; not human validation."}
        after = verify_source(source)
        summary["source_after"] = after
        if before != after:
            raise ValueError("Source manifest changed during analysis")
        summary["source_unchanged"] = True
        if not summary["conformance"]["passed"]:
            raise ValueError("Engineering conformance failed; partial evidence and diagnostics retained")
        summary["status"] = "finished"
    except Exception as exc:
        summary["status"] = "failed"
        summary["error"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        write(out / "summary.json", summary)
        render_index(out, summary)
        write(out / "HASH_MANIFEST.json", {"hash": "sha256",
              "scope": "Exact output file bytes; excludes this manifest; external frozen source verified separately.",
              "files": {str(p.relative_to(out)): sha(p) for p in sorted(out.rglob("*"))
                        if p.is_file() and p != out / "HASH_MANIFEST.json"}})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--source-demo", type=Path,
                        help="Existing frozen four-case simulation; omit to generate a fresh baseline")
    args = parser.parse_args()
    try:
        summary = run(args.out, args.source_demo)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f"Upgrade run failed: {exc}\n")
    print(json.dumps({"output": str(args.out), "status": summary["status"],
                      "analysed_campaign_attempts": summary["analysed_campaign_attempts"],
                      "new_campaign_attempts": summary["new_campaign_attempts"],
                      "source_unchanged": summary["source_unchanged"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
