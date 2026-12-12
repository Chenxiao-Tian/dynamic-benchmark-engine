#!/usr/bin/env python3
"""Reproduce commercial-integration engineering checks, with external gates blocked.

This generates fresh simulation evidence, actual blank reviewer packets,
predeclared quality audits, a diagnostic-as-product rejection control, and a
closed-snapshot restore exercise. No human answers or product calls are made.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import prepare_alignment_review, run_meeting_delivery
from totem_bench import __version__
from totem_bench.campaign import run_campaign
from totem_bench.core import digest, write_json
from totem_bench.release_gate import audit_campaign, read, require, sha
from totem_bench.temporal_fixtures import load_fixtures
from totem_bench.temporal_review import create_session, export_packet, verify_session


def _index(out, summary):
    links = [("meeting/index.html", "四部分会议复演", "完整维护者证据，含答案与隐藏状态"),
             ("static_handoff/reviewer_world_only/README.md", "静态首次审阅包", "3 份公开世界、通用协议及空白答案"),
             ("temporal/anchors.maintainer.json", "动态审阅交接索引", "10 个待分配会话；只导出第一个观察点"),
             ("audits/rescheduling.json", "改期证据审计", "摘要、账本、输入、轨迹和评分重放"),
             ("audits/expense.json", "报销证据审计", "独立评分策略，不混合平均"),
             ("restore_checks.json", "本地恢复演练", "复制已关闭快照后重做完整审计"),
             ("summary.json", "机器验收状态", "工程检查与外部验收分别记录")]
    rows = "".join(f'<tr><td><a href="{path}">{html.escape(name)}</a></td><td>{html.escape(note)}</td></tr>'
                   for path, name, note in links)
    page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    page += '<title>Totem 商业接入工程验收</title><style>body{font:16px/1.7 system-ui;max-width:1000px;margin:36px auto;padding:0 22px;color:#17324d}table{border-collapse:collapse;width:100%}td,th{padding:12px;border-bottom:1px solid #ccd8e1;text-align:left}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f0f4f8;padding:16px}.note{padding:18px;background:#fff3d6;border-left:5px solid #b87800}a{color:#086b93}</style>'
    page += '<h1>Totem · 商业接入工程验收</h1><p class="note">本页为维护者证据。工程验证通过不等于商业上线批准。当前没有真实 Totem 接口，独立人工评审为零；这些结论保持未通过。完整目录不得直接交给候选或首次审阅者。</p>'
    page += f'<p>引擎 {html.escape(__version__)} · 状态 {html.escape(summary["status"])}</p>'
    page += '<table><tr><th>交付入口</th><th>用途</th></tr>' + rows + '</table>'
    page += '<h2>证据分母</h2><pre>' + html.escape(json.dumps(summary["counts"], ensure_ascii=False, indent=2)) + '</pre>'
    page += '<p>恢复演练仅验证当前环境中的完整文件复制和只读重审，不能代替生产备份、灾难恢复或服务压测。门限是有限开发集的工程检查，不是通用商业 SLA。</p></html>'
    (out / "index.html").write_text(page, encoding="utf-8")


def run(output):
    requested = Path(output).absolute()
    require(not requested.exists() and not requested.is_symlink(), "Use a new output directory")
    out = requested.resolve()
    out.mkdir(parents=True, mode=0o700)
    sources = [ROOT / "pyproject.toml", *sorted((ROOT / "totem_bench").rglob("*.py")),
               *sorted((ROOT / "totem_bench/data").glob("*.json")), *sorted((ROOT / "scripts").glob("*.py"))]
    source_hashes = {p.relative_to(ROOT).as_posix(): sha(p) for p in sources}
    write_json(out / "source_manifest.json", {"engine_version": __version__, "files": source_hashes})
    summary = {"schema_version": "1.0", "engine_version": __version__, "status": "started",
               "started_at": datetime.now(timezone.utc).isoformat(), "commercial_release_approved": False,
               "real_totem_calls": 0, "independent_human_reviews": 0, "team_acceptance": "pending",
               "G1": "blocked_pending_independent_humans", "G2": "blocked_no_real_product_interface", "counts": {}}
    try:
        meeting = run_meeting_delivery.run(out / "meeting")
        require(meeting["status"] == "finished", "Meeting reproduction failed")
        handoff = prepare_alignment_review.prepare(out / "meeting", out / "static_handoff")
        anchors = []
        for episode in load_fixtures()["episodes"]:
            public_id = episode["public_id"]
            session = out / "temporal/coordinator_private" / public_id
            info = create_session(session, public_id)
            packet = out / "temporal/reviewer_current_only" / public_id / "checkpoint_000"
            delivery = export_packet(session, info["session_sha256"], packet, 0)
            verified = verify_session(session, info["session_sha256"])
            require(verified["submitted_checkpoints"] == 0 and not verified["revealed"], "Unexpected temporal submission/reveal")
            anchors.append({**info, "session_directory": str(session.relative_to(out)),
                            "reviewer_packet_directory": str(packet.relative_to(out)), "packet": delivery})
        write_json(out / "temporal/anchors.maintainer.json", {"sessions": anchors,
            "instruction": "Coordinator retains these anchors separately. Give each reviewer only their current packet; no coordinator directory.",
            "independent_human_reviews": 0})
        audits, restored, total = {}, {}, 0
        for domain in ("rescheduling", "expense"):
            config = read(out / "meeting/baseline/configs" / (domain + ".json"))
            config["campaign_id"] = "commercial-toolkit-engineering-" + domain
            require(config["arms"][1]["source"] == {"kind": "builtin", "mode": "reference"}, "Engineering target is not reference")
            config_path = out / "configs" / (domain + ".json")
            write_json(config_path, config)
            policy = {"schema_version": "1.0", "scope": "engineering", "policy_id": "public-development-smoke-" + domain,
                "frozen_at": datetime.now(timezone.utc).isoformat(), "campaign_config_sha256": digest(config),
                "suite_sha256": config["suite_sha256"], "target_arm": "B", "min_public_worlds": 1,
                "min_repetitions": 1, "min_all_required_pass_rate": 1.0, "max_ungraded_rate": 0.0,
                "max_critical_failures": 0, "max_p95_seconds": None, "max_total_cost_usd": None,
                "require_complete_usage": False}
            write_json(out / "policies" / (domain + ".json"), policy)  # Before any measured attempt.
            campaign = out / "campaigns" / domain
            report = run_campaign(config, campaign, config_source_path=config_path)
            total += len(report["rows"])
            anchor = sha(campaign / "manifest.json")
            audit = audit_campaign(campaign, manifest_sha256=anchor, policy=policy)
            require(audit["machine_checks_passed"], "Engineering evidence audit failed")
            write_json(out / "audits" / (domain + ".json"), audit)
            audits[domain] = {"status": audit["status"], "manifest_sha256": anchor,
                              "all_checks_passed": audit["machine_checks_passed"]}
            rejection_policy = {**deepcopy(policy), "scope": "product", "max_p95_seconds": 30,
                                "max_total_cost_usd": 1, "require_complete_usage": True}
            rejection = audit_campaign(campaign, manifest_sha256=anchor, policy=rejection_policy)
            require(not rejection["machine_checks_passed"] and "product_campaign" in rejection["failed_checks"],
                    "Diagnostic-as-product negative control was not rejected")
            write_json(out / "audits" / (domain + ".negative_control_not_product.json"), rejection)
            with tempfile.TemporaryDirectory(prefix="totem-restore-") as temp:
                target = Path(temp) / "restored"
                shutil.copytree(campaign, target)
                recovery = audit_campaign(target, manifest_sha256=anchor, policy=policy)
                require(recovery["machine_checks_passed"], "Copied snapshot failed recovery audit")
                restored[domain] = {"passed": True, "original_manifest_sha256": anchor,
                    "restored_manifest_sha256": sha(target / "manifest.json"), "verified_files": recovery["verified_files"],
                    "scope": "closed local file copy + read-only SQLite/ledger/grade replay, not production disaster recovery"}
        write_json(out / "restore_checks.json", restored)
        require(all(sha(ROOT / path) == value for path, value in source_hashes.items()), "Source changed during verification")
        summary.update(status="engineering_verification_passed", audits=audits, local_restore_passed=True,
            counts={"meeting_evidence": meeting["counts"], "additional_engineering_campaign_attempts": total,
                    "static_review_worlds": handoff["public_worlds"], "temporal_review_sessions": len(anchors),
                    "temporal_first_packets": len(anchors), "temporal_review_answers": 0,
                    "new_independent_semantic_tasks": 0, "real_totem_calls": 0, "independent_human_reviews": 0})
    except Exception as exc:
        summary.update(status="failed", error={"type": type(exc).__name__, "message": str(exc)})
        raise
    finally:
        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        write_json(out / "summary.json", summary)
        _index(out, summary)
        write_json(out / "HASH_MANIFEST.json", {"hash": "sha256", "scope": "all evidence except this manifest; not authentication",
            "files": {p.relative_to(out).as_posix(): sha(p) for p in sorted(out.rglob("*"))
                      if p.is_file() and p != out / "HASH_MANIFEST.json"}})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        summary = run(args.out)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
