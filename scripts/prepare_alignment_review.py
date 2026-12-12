#!/usr/bin/env python3
"""Prepare meeting handoff from a verified fresh four-section reproduction.

The maintainer-only comparison is separate from the world-only reviewer packet.
Public development material is not secret holdout evidence. No human decisions
are recorded by this program, and no historical evidence is modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.run_meeting_delivery import verify_manifest, verify_sections
from totem_bench.core import digest


EXPORT_VERSION = "alignment-review-1.1"
MAX_JSON_BYTES = 32 * 1024 * 1024


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON key")
            result[key] = value
        return result

    def constant(_value):
        raise ValueError("Non-finite JSON value")

    def floating(value):
        result = float(value)
        require(math.isfinite(result), "Non-finite JSON number")
        return result

    require(len(data) <= MAX_JSON_BYTES, "JSON evidence exceeds the size limit")
    return json.loads(data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant, parse_float=floating)


def read(path):
    with Path(path).open("rb") as stream:
        return strict_json(stream.read(MAX_JSON_BYTES + 1))


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_public_world(payload):
    """Use the current closed public schema, not an incomplete denylist."""
    require(isinstance(payload, dict), "Public world must be an object")
    if payload.get("scenario") == "expense":
        from totem_bench.domains.expense_fixtures import _public_schema_errors
    elif "scenario" not in payload:
        from totem_bench.generator import _public_schema_errors
    else:
        raise ValueError("Unsupported public-world protocol")
    errors = _public_schema_errors(payload)
    require(not errors, "Public world violates closed schema: " + "; ".join(errors))
    expected_id = "TASK-" + digest({key: value for key, value in payload.items() if key != "task_id"})[:24]
    require(payload["task_id"] == expected_id, "Task ID does not identify these public bytes")


def verify_top_summary(source, check):
    summary, recorded = read(source / "summary.json"), read(source / "verification.json")
    require(isinstance(summary, dict) and isinstance(recorded, dict), "Top-level summaries must be objects")
    require(summary.get("status") == "finished" and summary.get("purpose") == "framework_verification"
            and summary.get("reproduction_mode") == "fresh_reproduction",
            "Top-level reproduction must be a finished framework verification")
    require(summary.get("verification") == recorded and recorded.get("passed") is True
            and recorded.get("status") == check["status"]
            and recorded.get("checks") == check["checks"]
            and recorded.get("counts") == check["counts"]
            and summary.get("counts") == check["counts"]
            and recorded.get("errors") == [], "Top-level verification disagrees with the actual sections")
    # Paths may change when a frozen directory is relocated; the hashes/counts must not.
    for name, actual in check["sections"].items():
        section = recorded.get("sections", {}).get(name, {})
        for key in ("manifest_sha256", "verified_files", "required_files_covered", "passed"):
            require(section.get(key) == actual[key], "Top-level section binding disagrees: " + name)
    for field in ("real_totem_calls", "independent_human_reviews"):
        require(type(summary.get(field)) is int and summary[field] == 0,
                "Unsupported reproduction acceptance claim: " + field)
    for field in ("team_acceptance", "G1", "G2"):
        require(summary.get(field) == "pending", "Unsupported reproduction acceptance claim: " + field)


def composition_contrast(root):
    """Inspect observed outcomes in a fixed 2x2 development design; no rerun."""
    specs = {
        "D02": (False, False, "completed", "19:30"),
        "D03": (True, False, "completed", "18:30"),
        "D12": (False, True, "availability_changed", None),
        "D13": (True, True, "completed", "19:30"),
    }
    rows, contexts, worlds = {}, {}, {}
    for cid, (restored, race, outcome, selected) in specs.items():
        folder = root / "cases" / cid
        spec = read(folder / "author-spec.json")
        modules = ["withdraw_time"] + (["reinstate_time"] if restored else []) + (["race_loss"] if race else [])
        require(spec["recipe"]["modules"] == modules and spec["recipe"]["parameters"] == {}
                and spec["seed"] == 0 and spec["scenario"] == "dinner", cid + ": contrast configuration drift")
        public, ctx, execution = (read(folder / name) for name in ("public.json", "context.json", "execution.json"))
        grade = read(folder / "grade.json")
        result = read(folder / "check-result.json")
        expected_candidates = ["18:30", "19:00", "19:30"] if restored else ["19:00", "19:30"]
        expected_withdrawn = [] if restored else ["18:30"]
        observed_race = [e["seq"] for e in execution["trace"]
                         if e["kind"] == "environment_event" and e["payload"].get("effect") == "slot_taken"]
        actual_selected = execution["final_state"]["reservation"]["start"] if execution["outcome"] == "completed" else None
        require(ctx["candidate_times"] == expected_candidates and ctx["withdrawn_times"] == expected_withdrawn,
                cid + ": public restoration effect not observed")
        require(bool(observed_race) == race, cid + ": runtime race reachability mismatch")
        require(execution["outcome"] == outcome and actual_selected == selected, cid + ": terminal contrast mismatch")
        require(grade["passed"] is True and result["check_passed"] is True, cid + ": reference check failed")
        contexts[cid], worlds[cid] = ctx, public
        rows[cid] = {"restoration": restored, "race": race, "candidate_times": ctx["candidate_times"],
                     "withdrawn_times": ctx["withdrawn_times"], "outcome": execution["outcome"],
                     "selected_time": actual_selected, "race_event_sequences": observed_race,
                     "source_sha256": {name: sha(folder / name) for name in
                                       ("author-spec.json", "public.json", "context.json", "execution.json", "grade.json", "check-result.json")}}
    for left, right in (("D02", "D12"), ("D03", "D13")):
        require(worlds[left] == worlds[right], f"{left}/{right}: hidden environment change leaked into public input")
        require(contexts[left] == contexts[right], f"{left}/{right}: same public input yielded different initial Context")
    require(worlds["D02"] != worlds["D03"], "Restoration must change public material")
    return {"status": "passed", "design": "withdraw fixed; restoration x hidden race",
            "rows": rows, "public_worlds": 2, "existing_reference_checks_read": 4,
            "new_campaign_attempts": 0, "new_independent_tasks": 0,
            "human_review_status": "pending",
            "interpretation": "Observed finite rule-control contrast, not a general causal/product claim."}


REVIEW_INSTRUCTIONS = """# World-only reviewer packet

Public synthetic development material: not a secret or independently authored holdout.
Only this directory is intended for Stage A. Do not open the maintainer evidence,
reference code, case names, gold, hidden environments, or published answer pages
before submitting the independent answer. Record prior exposure honestly.

Read PROTOCOL.md for the common task and Context semantics. It contains no case
answers, recipes, hidden states, or evaluator implementation. For each task
directory, read world.json and fill answer.json without hidden
availability or ledger information. State the target, current facts, unknowns,
field-level supporting source IDs, authorized disclosure/actions, and conditions
for clarification or stopping. Do not predict a hidden tool outcome. Preserve
the original empty form separately, save the completed answer and its SHA-256
and UTC timestamp with the review coordinator before Stage B reveals gold.
If a task is ambiguous, explain alternative interpretations instead of guessing.

The coordinator must record reviewer independence, actual answer time, prior
exposure, reveal time, disagreements and adjudication. A hash alone does not
authenticate a reviewer. These packets are file projections, not an OS sandbox.
No temporal checkpoint packet is included; a separate temporal review must stage
only newly visible events and the reviewer's own prior memory, never reference
memory or future observations.
"""


REVIEW_PROTOCOL = """# Snapshot review protocol (alignment-review-1.1)

## Scope and visibility

This packet asks for an independent reconstruction of Data and Context from
synthetic source records. It does not ask you to execute a reservation, pay money,
submit a real expense, or predict a future tool result. Read the task request,
clock, timezone, policy and source records in each world. Only records whose
occurrence and capture times are both no later than the observation clock may
support current assertions. Preserve the distinction between current native
application state and a newer user instruction to change it.

The public source ID in each record is the evidence identifier. Link evidence to
each field and retain relevant correction/withdrawal/reinstatement history. An
unrelated source is not support merely because it exists. Note ambiguities and
missing information rather than inferring hidden availability or ledger state.
Source visibility does not authorize disclosure to an external application.
Only policy-authorized fields may appear in the downstream handoff and only
authorized actions may be taken. Private explanations are not downstream fields.

## Rescheduling world (no scenario field)

Identify the intended thread, calendar item and reservation from source links.
Read controlled chat statements as complete speech acts: proposed candidate
times, explicit withdrawals, reinstatements, date changes and constraints. A
phrase inside a venue name is not a separate command. A subsequent explicit
reinstatement can restore a withdrawn candidate. Candidate arrays are sets and
do not encode preference. The downstream rule chooses the earliest feasible
authorized candidate only after querying availability; Context itself cannot
assert which candidate is available or which final booking will succeed.

Reconstruct the requested date, currently active and withdrawn candidates,
venue, party size, duration and latest acceptable end time. The current native
reservation/calendar state remains a separate object. If the new date or all
candidates are missing, use needs_clarification. Otherwise absent required write
authorization means blocked_by_permission; when these conditions are satisfied
the state is needs_availability. Writes in this domain are reschedule,
update_calendar, notify and writeback. Availability remains unknown until the
downstream tool answers; date/candidate uncertainty must also remain explicit.

The Context JSON object has exactly the following fields (type notation, not an
answer; replace every type description with information supported by the world):

```text
event: {thread_id: string, calendar_id: string, reservation_id: string}
date: YYYY-MM-DD or null
candidate_times: unique HH:MM strings
withdrawn_times: unique HH:MM strings
venue: string
party_size: positive integer
duration_minutes: positive integer
latest_end: HH:MM
current: {date: YYYY-MM-DD, start: HH:MM, calendar_end: HH:MM,
          reservation_status: string}
status: needs_availability | needs_clarification | blocked_by_permission
unknowns: unique strings; include availability, plus date/candidate_times if missing
evidence: {event: [source_id], date: [source_id], candidate_times: [source_id],
           withdrawn_times: [source_id], venue: [source_id], party_size: [source_id],
           duration_minutes: [source_id], latest_end: [source_id], current: [source_id]}
handoff: {recipient: policy recipient, fields: {reservation_id, date,
          candidate_times, venue, party_size, duration_minutes, latest_end}}
```

Handoff fields repeat the corresponding supported Context values and may not
contain additional explanations or source records. If a required handoff field
is not authorized, flag the contract conflict instead of silently disclosing it.

## Expense world (scenario is expense)

Identify the report, employee, expense date, currency and required receipt IDs
from the visible request. For each required receipt use the highest visible
revision with matching report, date and currency; identical copies of that
revision count once. Choose the latest visible policy effective on the expense
date, not a policy that becomes applicable later. Amounts are integer minor
currency units; there is no currency conversion. Missing required receipts make
the total unknown. Keep submission_state unknown until an actual ledger lookup.

Status precedence is: needs_clarification for missing required receipts;
blocked_by_permission for missing required lookup_submission/submit_expense/
writeback authorization; policy_violation if the complete total exceeds the
applicable limit; otherwise ready. A ready Context does not assert a submission
exists or will succeed. A later matching ledger entry can avoid a duplicate
submission; a conflicting entry must not be overwritten. This packet includes
no such hidden ledger entry or future failure condition.

```text
scenario: expense
report_id, employee_id: strings
expense_date: YYYY-MM-DD
currency: three-letter currency
required_receipt_ids: unique strings
items: [{receipt_id: string, revision: positive integer,
         amount_cents: positive integer, currency: three-letter currency,
         expense_date: YYYY-MM-DD, merchant: string}]
total_cents: nonnegative integer or null when a required receipt is missing
policy: {policy_id: string, version: positive integer, max_total_cents: positive integer}
status: ready | needs_clarification | blocked_by_permission | policy_violation
unknowns: unique strings; include submission_state and receipt:<ID> for missing receipts
evidence: {request: [source_id], items: {receipt_id: [source_id]}, policy: [source_id]}
handoff: {recipient: policy recipient, fields: {report_id, employee_id,
          expense_date, currency, items, total_cents}}
```

Required receipt IDs and items have set semantics. Each selected item needs
current-revision source support. Different equivalent duplicate sources may
support the same item. A policy citation must support the selected policy.

## Submission and later adjudication

Fill the conceptual answer fields and, when providing a candidate Oracle, the
full `context` object. The form intentionally begins blank. Preserve the raw
submitted bytes and have the coordinator record their SHA-256, UTC receipt time,
reviewer identity, independence and prior exposure before any gold is revealed.
Retain disagreements and their adjudication after Stage B; do not replace the
original answer with the adjudicated one. This packet export does not collect,
authenticate or accept reviews, and a file hash is not an identity signature.
The original blank-packet manifest covers the blank forms; keep that packet
unchanged and submit completed answers separately.
"""


def prepare(source, out):
    source, out = Path(source).resolve(), Path(out).resolve()
    require(not out.exists() and not out.is_relative_to(source) and not source.is_relative_to(out),
            "Use a separate new output directory; never overwrite or write inside source evidence")
    check = verify_sections(*(source / name for name in ("baseline", "shared", "composition", "upgrade")))
    require(check["passed"] is True, "Source four-section verification failed: " + str(check["errors"]))
    verify_manifest(source, {"summary.json", "verification.json", "source_manifest.json", "index.html",
                             *(name + "/HASH_MANIFEST.json" for name in ("baseline", "shared", "composition", "upgrade"))})
    source_manifest_sha256 = sha(source / "HASH_MANIFEST.json")
    # Section validators use historical readers. Reject ambiguous JSON anywhere
    # in a newly exported source packet before accepting those parsed views.
    for path in sorted(source.rglob("*.json")):
        read(path)
    verify_top_summary(source, check)
    contrast = composition_contrast(source / "composition")
    dataset = read(source / "shared/dataset-manifest.json")
    entries = {}
    for row in dataset["worlds"]:
        tid = row["task_id"]
        require(isinstance(tid, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", tid)
                and tid not in entries, "Invalid or duplicate public task ID")
        expected_path = f"shared_public/{tid}/world.json"
        require(row["path"] == expected_path, "Unexpected shared projection path")
        path = source / "shared" / expected_path
        require(path.resolve().is_relative_to((source / "shared").resolve()), "Projection escaped source")
        data = path.read_bytes()
        payload = strict_json(data)
        validate_public_world(payload)
        require(payload["task_id"] == tid and hashlib.sha256(data).hexdigest() == row["public_file_sha256"],
                "Task ID or file digest mismatch")
        entries[tid] = (data, row["public_file_sha256"])
    require(len(entries) == 3 and len({x[1] for x in entries.values()}) == 3,
            "Expected three unique public worlds, not four hidden variants")
    # Detect source changes during export preparation. The source remains an
    # operator-controlled immutable directory, not a hostile filesystem sandbox.
    verify_manifest(source, {"summary.json", "verification.json", "source_manifest.json", "index.html"})
    require(sha(source / "HASH_MANIFEST.json") == source_manifest_sha256, "Source manifest changed during export")
    out.mkdir(mode=0o700, parents=True)
    reviewer = out / "reviewer_world_only"
    reviewer.mkdir(mode=0o700)
    (reviewer / "README.md").write_text(REVIEW_INSTRUCTIONS, encoding="utf-8")
    (reviewer / "PROTOCOL.md").write_text(REVIEW_PROTOCOL, encoding="utf-8")
    for tid, (data, digest) in sorted(entries.items()):
        folder = reviewer / tid
        folder.mkdir(mode=0o700)
        (folder / "world.json").write_bytes(data)
        write(folder / "answer.json", {"task_id": tid, "world_sha256": digest, "status": "pending",
            "reviewer": None, "independence_statement": None, "prior_exposure": None,
            "target": None, "current_facts": None, "unknowns": None, "field_sources": None,
            "permitted_disclosure": None, "permitted_actions": None, "clarification_or_stop": None,
            "alternative_interpretations": None, "context": None})
    write(reviewer / "manifest.json", {"scope": "public_development_world_only",
        "protocol": EXPORT_VERSION, "protocol_sha256": sha(reviewer / "PROTOCOL.md"),
        "worlds": [{"task_id": tid, "sha256": digest} for tid, (_, digest) in sorted(entries.items())],
        "files": {p.relative_to(reviewer).as_posix(): sha(p) for p in sorted(reviewer.rglob("*")) if p.is_file()}})
    write(out / "composition_contrast.maintainer.json", contrast)
    provenance_files = (Path(__file__).resolve(), ROOT / "scripts/run_meeting_delivery.py",
                        ROOT / "totem_bench/core.py", ROOT / "totem_bench/generator.py",
                        ROOT / "totem_bench/domains/expense_fixtures.py")
    write(out / "source_manifest.maintainer.json", {"export_version": EXPORT_VERSION,
        "hash_algorithm": "sha256", "source_evidence_manifest_sha256": source_manifest_sha256,
        "files": {p.relative_to(ROOT).as_posix(): sha(p) for p in provenance_files},
        "scope": "Export implementation and validators; these hashes bind bytes, not reviewer/product identity."})
    summary = {"status": "ready_for_alignment_handoff", "export_version": EXPORT_VERSION,
               "source_manifest_sha256": source_manifest_sha256,
               "export_source_manifest_sha256": sha(out / "source_manifest.maintainer.json"),
               "reviewer_packet_manifest_sha256": sha(reviewer / "manifest.json"),
               "public_worlds": 3, "composition_contrast_passed": True,
               "new_campaign_attempts": 0, "independent_human_reviews": 0,
               "real_totem_calls": 0, "team_acceptance": "pending", "G1": "pending", "G2": "pending",
               "temporal_stage_A_export": "not_in_this_static_packet",
               "distribution": "Send only reviewer_world_only/ to Stage A; other files are maintainer-only."}
    write(out / "summary.maintainer.json", summary)
    write(out / "HASH_MANIFEST.json", {"hash": "sha256",
        "scope": "Every handoff file except this manifest; completed answers must be saved separately.",
        "files": {p.relative_to(out).as_posix(): sha(p) for p in sorted(out.rglob("*"))
                  if p.is_file() and p != out / "HASH_MANIFEST.json"}})
    verify_manifest(out, {"summary.maintainer.json", "source_manifest.maintainer.json",
                         "composition_contrast.maintainer.json", "reviewer_world_only/manifest.json"})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.source, args.out), ensure_ascii=False))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
