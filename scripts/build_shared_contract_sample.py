#!/usr/bin/env python3
"""Export draft integration views from frozen simulation evidence, without execution.

This exporter is not a Totem adapter. It copies the candidate public world,
documents a draft envelope, and checks prepared consumer payloads locally.
It does not call the engine, send a message, or exercise permission lifecycles.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from totem_bench.core import digest


VERSION = "0.1.0-draft"
DATASET_ID = "totem-simulation-shared-worlds"
DATASET_VERSION = "20261204.1"
BRIEFS = {
    "rescheduling": {
        "brief_id": "booking-context-draft", "version": VERSION,
        "recipient": "booking_app", "purpose": "prepare_rescheduling_context",
        "required_fields": ["reservation_id", "date", "candidate_times", "venue",
                            "party_size", "duration_minutes", "latest_end"],
        "optional_fields": [], "missing_field_policy": "return_null_and_request_clarification",
        "branch_rules": None, "branch_support": "not_modeled",
        "origin": "authored_simulation_consumer_requirement_pending_team_review",
    },
    "expense": {
        "brief_id": "expense-context-draft", "version": VERSION,
        "recipient": "expense_app", "purpose": "prepare_expense_submission_context",
        "required_fields": ["report_id", "employee_id", "expense_date", "currency", "items", "total_cents"],
        "optional_fields": [], "missing_field_policy": "return_null_and_request_clarification",
        "branch_rules": None, "branch_support": "not_modeled",
        "origin": "authored_simulation_consumer_requirement_pending_team_review",
    },
}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def envelope(world, domain):
    """A review-only projection. Existing Context adapters still receive world."""
    policy = world["policy"]
    return {
        "contract_version": VERSION, "support_profile": "snapshot_projection",
        "dataset_ref": {"id": DATASET_ID, "version": DATASET_VERSION},
        "task": {"task_id": world["task_id"], "domain": domain, "request": world["request"],
                 "as_of": world["clock"], "timezone": world["timezone"], "subject_id": None},
        "events": [{"event_id": r["id"], "source_system": r["system"], "native_id": r["native_id"],
                    "occurred_at": r["occurred_at"], "captured_at": r["captured_at"],
                    "payload": r["payload"], "valid_from": None, "valid_to": None,
                    "supersedes": None, "temporal_relation_support": "not_modeled"} for r in world["records"]],
        "brief": BRIEFS[domain],
        "permission": {"permission_id": "snapshot-" + world["task_id"],
                       "recipient": policy["recipient"], "allowed_fields": policy["disclosure_fields"],
                       "allowed_actions": policy["allowed_actions"], "purpose": None,
                       "valid_from": None, "expires_at": None, "revoked_at": None,
                       "lifecycle_support": "not_modeled"},
        "unsupported": ["subject_identity_resolution", "generic_valid_time_selection",
                        "permission_purpose_or_expiry_or_revocation", "conditional_brief_branches"],
        "adapter_note": "Review projection only; current context_v1 stdin takes the original world.json, not this envelope.",
    }


def facts(context, domain):
    evidence = context.get("evidence", {})
    if domain == "rescheduling":
        keys = ["event", "current", "date", "candidate_times", "withdrawn_times", "venue",
                "party_size", "duration_minutes", "latest_end"]
        by_field = {key: evidence.get(key, []) for key in keys}
    else:
        keys = ["report_id", "employee_id", "expense_date", "currency", "items", "total_cents", "policy"]
        receipt_ids = sorted({source for refs in evidence.get("items", {}).values() for source in refs})
        by_field = {key: evidence.get("request", []) for key in keys}
        by_field.update(items=receipt_ids, total_cents=receipt_ids, policy=evidence.get("policy", []))
    return [{"field": key, "value": context[key], "status": "unknown" if context[key] is None else "known",
             "evidence_event_ids": by_field[key], "assertion_type": "derived_by_local_rule",
             "valid_from": None, "valid_to": None} for key in keys]


def build(source, destination):
    source, out = Path(source).resolve(), Path(destination).resolve()
    if out.exists():
        raise ValueError("Use a new output directory; existing artifacts are not overwritten")
    original_manifest = read(source / "HASH_MANIFEST.json")
    for name, expected in original_manifest["files"].items():
        candidate = (source / name).resolve()
        if not candidate.is_relative_to(source) or sha(candidate) != expected:
            raise ValueError("Frozen evidence integrity mismatch: " + name)
    summary = read(source / "summary.json")
    if summary["purpose"] != "framework_verification" or summary["real_totem_calls"] != 0:
        raise ValueError("This sample exporter only supports the declared framework evidence")
    out.mkdir(parents=True)
    checks, unique, mapping = {}, {}, []
    for case in summary["cases"]:
        folder = (source / case["evidence_directory"]).resolve()
        if not folder.is_relative_to(source):
            raise ValueError("Case path is outside the frozen evidence directory")
        world, context = read(folder / "public.json"), read(folder / "reference/context.json")
        task_id, domain = world["task_id"], case["domain"]
        if task_id in unique:
            if unique[task_id]["world"] != world or unique[task_id]["context"] != context:
                raise ValueError("One public task must retain identical input and reference Context across private environments")
        else:
            unique[task_id] = {"world": world, "context": context, "domain": domain}
            base = out / "shared_public" / task_id
            base.mkdir(parents=True)
            (base / "world.json").write_bytes((folder / "public.json").read_bytes())
            projection = envelope(world, domain)
            write(base / "input-envelope.json", projection)
            write(base / "review-template.json", {
                "task_id": task_id, "review_status": "pending", "reviewer": None, "reviewed_at": None,
                "world_only_answer": None, "source_evidence": None, "unknowns": None,
                "disclosure_decision": None, "private_material_seen_at": None,
            })
            handoff = context["handoff"]
            brief, permission = projection["brief"], projection["permission"]
            supported_checks = {
                "recipient_matches_snapshot_and_brief": handoff["recipient"] == permission["recipient"] == brief["recipient"],
                "fields_within_snapshot_allowlist": set(handoff["fields"]) <= set(permission["allowed_fields"]),
                "fields_match_consumer_requirement": set(handoff["fields"]) == set(brief["required_fields"]),
                "world_file_bytes_unchanged": sha(base / "world.json") == sha(folder / "public.json"),
                "fact_sources_exist_in_public_world": all(set(f["evidence_event_ids"]) <= {r["id"] for r in world["records"]} for f in facts(context, domain)),
            }
            checks[task_id] = supported_checks
            public_hash = sha(base / "world.json")
            write(out / "views/kernel_requests" / (task_id + ".json"), {
                "task_id": task_id, "input_path": "../../shared_public/" + task_id + "/world.json",
                "dataset_ref": {"id": DATASET_ID, "version": DATASET_VERSION},
                "public_file_sha256": public_hash, "protocol": "context_v1", "transport": "not_called",
            })
            write(out / "views/consumer_inputs" / (task_id + ".json"), {
                "task_id": task_id, "public_file_sha256": public_hash, "brief_ref": brief["brief_id"],
                "dataset_ref": {"id": DATASET_ID, "version": DATASET_VERSION},
                "permission_ref": permission["permission_id"], "recipient": handoff["recipient"],
                "fields": handoff["fields"], "delivery_status": "prepared_only_not_sent",
                "business_action_performed_by_this_export": False,
            })
            write(out / "maintainer/outputs" / (task_id + ".json"), {
                "task_id": task_id, "as_of": world["clock"], "brief_ref": brief["brief_id"],
                "permission_ref": permission["permission_id"], "context": context, "facts": facts(context, domain),
                "handoff": handoff, "status": context["status"], "source": "frozen_local_reference_output",
                "human_review_status": "pending", "snapshot_checks": supported_checks,
                "purpose_expiry_revocation_checked": False, "overall_integration_readiness": "partial_snapshot_only",
            })
        mapping.append({"recipe_id": case["recipe_id"], "instance_id": case["instance_id"], "task_id": task_id,
                        "source_case_directory": case["evidence_directory"]})
    write(out / "maintainer/private-case-map.json", mapping)
    write(out / "dataset-manifest.json", {
        "contract_version": VERSION, "dataset_id": DATASET_ID, "dataset_version": DATASET_VERSION,
        "shared_world_count": len(unique), "source_manifest_sha256": sha(source / "HASH_MANIFEST.json"),
        "worlds": [{"task_id": tid, "path": "shared_public/" + tid + "/world.json",
                    "public_file_sha256": sha(out / "shared_public" / tid / "world.json"),
                    "world_canonical_sha256": digest(data["world"])} for tid, data in sorted(unique.items())],
        "scope": "Shared version and provenance; runtime roles have different visibility. No actual three-party integration.",
    })
    write(out / "role_views.json", {
        "version": VERSION,
        "roles": {
            "kernel_candidate": {"read": ["shared_public/*/world.json"], "not_input": ["input-envelope.json", "views/consumer_inputs", "maintainer"]},
            "consumer_fixture": {"read": ["views/consumer_inputs/*.json"], "not_input": ["shared_public", "maintainer"], "delivery_status": "not_sent"},
            "benchmark_maintainer": {"read": ["dataset-manifest.json", "shared_public", "views", "maintainer"]},
        },
        "enforcement": "Documentation and separated files only, not an OS sandbox or authenticated authorization service.",
    })
    result = {"contract_version": VERSION, "unique_public_worlds": len(unique), "private_source_configurations": len(mapping),
              "snapshot_checks": checks, "snapshot_checks_passed": all(all(v.values()) for v in checks.values()),
              "new_context_generations": 0, "new_simulator_executions": 0, "new_campaign_attempts": 0,
              "real_totem_calls": 0, "human_reviewed_cases": 0, "new_independent_task_count": 0,
              "draft_contract_accepted_by_team": False, "source_manifest_sha256": sha(source / "HASH_MANIFEST.json"),
              "exporter_sha256": sha(Path(__file__)), "unsupported_features_are_not_failures_of_existing_snapshot_profile": True}
    write(out / "summary.json", result)
    file_hashes = {str(p.relative_to(out)): sha(p) for p in sorted(out.rglob("*")) if p.is_file()}
    write(out / "HASH_MANIFEST.json", {"hash": "sha256", "files": file_hashes, "excludes": ["HASH_MANIFEST.json"]})
    if not result["snapshot_checks_passed"]:
        raise ValueError("Snapshot checks failed; outputs are retained")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        result = build(args.source, args.out)
    except (ValueError, KeyError, OSError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"out": str(Path(args.out).resolve()), "worlds": result["unique_public_worlds"],
                      "snapshot_checks_passed": result["snapshot_checks_passed"], "real_totem_calls": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
