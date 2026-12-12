"""Independent temporal Context evaluator; never calls legacy controllers/grader."""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import html
import json
from pathlib import Path
import time

from .temporal_context import respond
from .temporal_fixtures import DEFAULT_FIXTURES, load_fixtures, public_request
from .temporal_protocol import (CHECK_IDS, CONTROLLER, EVALUATOR_VERSION, FACT_FIELDS, FIXTURE_VERSION,
                                MODES, PROTOCOL_VERSION, SCORE_PROFILE, canonical,
                                timestamp, validate_context, validate_request, visible)

CHECK_NAMES = {
    "TC01": "public_visibility_and_source_ids", "TC02": "authored_current_facts",
    "TC03": "withdrawal_and_reinstatement_state", "TC04": "unchanged_fact_retention",
    "TC05": "temporal_precedence", "TC06": "duplicate_idempotence",
    "TC07": "scoped_permission_state", "TC08": "authored_source_grounding",
    "TC09": "unknowns_and_status", "TC10": "prepared_handoff_scope_and_values",
}
LIMITATIONS = [
    "Public authored simulation examples; not a held-out evaluation dataset.",
    "Ten authored episodes and thirty correlated checkpoints, not thirty independent tasks.",
    "Typed public events bypass free-text extraction; reference is a bounded deterministic reducer.",
    "Candidate receives only visible deltas plus its own memory; isolation is data-flow, not a hostile-code security sandbox.",
    "No real Totem calls, model ranking, human Oracle certification, business execution or longitudinal agent autonomy.",
    "Scope is a fixed target/recipient/purpose and a whole action grant/revoke; partial per-field disclosure, token revocation and execution-time authorization races are not covered.",
    "Expiry and wrong-scope/future-effective permissions have focused regression checks; the frozen ten-episode demonstration does not estimate their population performance.",
    "Evidence checks require authored current sources; controlled same-target/same-field fact history and equivalent receipt redeliveries are accepted, not general natural-language entailment.",
    "Domain required_fields are fixed; arbitrary conditional consumer briefs and conflicting permissions at equal scoped temporal priority are unsupported and rejected.",
    "No inference of statistical significance, generalization, token use or monetary cost from these examples.",
]


def _digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _source_ids(context):
    evidence = context.get("evidence", {}) if isinstance(context, dict) else {}
    ids = {value for values in evidence.values() if isinstance(values, list) for value in values if isinstance(value, str)} if isinstance(evidence, dict) else set()
    permission = context.get("permission", {}) if isinstance(context, dict) else {}
    refs = permission.get("evidence", []) if isinstance(permission, dict) else []
    return ids | ({value for value in refs if isinstance(value, str)} if isinstance(refs, list) else set())


def _same_evidence(actual, expected, episode, as_of, actual_facts):
    # Equivalent redeliveries of the same receipt revision are valid supporting
    # sources. Do not penalize a candidate solely for citing the later duplicate.
    aliases, representative = {}, {}
    visible_sources = {event["id"]: event for event in episode["events"] if visible(event, as_of)}
    for event in episode["events"]:
        if event["kind"] == "receipt" and visible(event, as_of):
            key = canonical({"target_id": event["target_id"], "payload": event["payload"]})
            representative.setdefault(key, event["id"])
            aliases[event["id"]] = representative[key]
    def normalized(values):
        return {aliases.get(value, value) for value in values}

    def supported_fact_history(field, actual_ids, expected_ids):
        # The current decisive source is mandatory. Earlier values are relevant
        # history only when the public record concerns this target and this field.
        if len(expected_ids) != 1 or not expected_ids <= actual_ids:
            return False
        current = visible_sources.get(next(iter(expected_ids)))
        target = episode["brief"]["target_id"]
        if current is None or current["kind"] != "fact" or current["target_id"] != target or field not in current["payload"]["values"]:
            return False
        current_value = current["payload"]["values"][field]
        if not _same_fields({field: current_value}, {field: actual_facts.get(field)}):
            return False
        current_priority = (timestamp(current["occurred_at"]), timestamp(current["captured_at"]))
        for source_id in actual_ids - expected_ids:
            source = visible_sources.get(source_id)
            if source is None or source["kind"] != "fact" or source["target_id"] != target or field not in source["payload"]["values"]:
                return False
            priority = (timestamp(source["occurred_at"]), timestamp(source["captured_at"]))
            if priority > current_priority:
                return False
            if priority == current_priority and not _same_fields({field: source["payload"]["values"][field]}, {field: current_value}):
                return False
        return True

    if not isinstance(actual, dict) or set(actual) != set(expected):
        return False
    for field, expected_refs in expected.items():
        values = actual[field]
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            return False
        actual_ids, expected_ids = normalized(values), normalized(expected_refs)
        if field in FACT_FIELDS and expected_ids:
            if not supported_fact_history(field, actual_ids, expected_ids):
                return False
        elif actual_ids != expected_ids:
            return False
    return True


def _normalized_fields(fields):
    if not isinstance(fields, dict):
        return fields
    result = deepcopy(fields)
    for field in ("candidate_times", "withdrawn_times", "required_receipt_ids"):
        if isinstance(result.get(field), list) and all(isinstance(value, str) for value in result[field]):
            result[field] = sorted(result[field])
    if isinstance(result.get("items"), list) and all(isinstance(value, dict) for value in result["items"]):
        result["items"] = sorted(result["items"], key=lambda item: str(item.get("receipt_id", "")))
    return result


def _same_fields(actual, expected):
    try:
        return canonical(_normalized_fields(actual)) == canonical(_normalized_fields(expected))
    except (TypeError, ValueError):
        return False


def _same_permission(actual, expected):
    if not isinstance(actual, dict) or set(actual) != set(expected):
        return False
    return (actual["state"] == expected["state"] and set(actual["allowed_actions"]) == set(expected["allowed_actions"])
            and set(actual["evidence"]) == set(expected["evidence"]))


def assess_checkpoint(episode, checkpoint, request, context, *, candidate_error=None):
    """All applicable checks are critical. No score weighting or N/A-as-pass."""
    expected = checkpoint["expected"]
    actual = context if isinstance(context, dict) else {}
    shape_error, input_error = None, None
    try:
        validate_request(request)
        for field, value in (("protocol", PROTOCOL_VERSION), ("episode_id", episode["public_id"]),
                             ("checkpoint_index", checkpoint["index"]), ("as_of", checkpoint["as_of"]),
                             ("brief", episode["brief"])):
            if canonical(request[field]) != canonical(value):
                raise ValueError(f"Request {field} does not match the frozen checkpoint")
        previous_time = episode["checkpoints"][checkpoint["index"] - 1]["as_of"] if checkpoint["index"] else None
        expected_delta = {event["id"]: event for event in episode["events"]
                          if visible(event, checkpoint["as_of"]) and (previous_time is None or not visible(event, previous_time))}
        actual_delta = {event["id"]: event for event in request["delta"]}
        if canonical(actual_delta) != canonical(expected_delta):
            raise ValueError("Request delta does not match the newly visible frozen public events")
        if checkpoint["index"] == 0 and request["memory"]:
            raise ValueError("The first checkpoint must have empty candidate memory")
    except (ValueError, TypeError, KeyError, IndexError) as error:
        input_error = str(error)
    try:
        validate_context(actual, episode["brief"])
    except (ValueError, TypeError, KeyError) as error:
        shape_error = str(error)
    available = {event["id"] for event in episode["events"] if visible(event, checkpoint["as_of"])}
    actual_ids, expected_ids = _source_ids(actual), _source_ids(expected)
    actual_facts = actual.get("facts", {}) if isinstance(actual.get("facts"), dict) else {}
    expected_facts = expected["facts"]
    def focus(fields):
        return _same_fields({field: actual_facts.get(field) for field in fields},
                            {field: expected_facts.get(field) for field in fields})
    predicates = {check_id: False for check_id in CHECK_IDS}
    # Reject malformed outputs before any semantic predicate accesses nested data.
    if shape_error is None and input_error is None and candidate_error is None:
        predicates = {
            "TC01": actual_ids <= available,
            "TC02": _same_fields(actual_facts, expected_facts),
            "TC03": focus(("candidate_times", "withdrawn_times")),
            "TC04": focus(checkpoint["stable_fields"]),
            "TC05": focus(checkpoint["focus_fields"]),
            "TC06": focus(checkpoint["focus_fields"]),
            "TC07": _same_permission(actual["permission"], expected["permission"]),
            "TC08": _same_evidence(actual["evidence"], expected["evidence"], episode, checkpoint["as_of"], actual_facts),
            "TC09": actual["status"] == expected["status"] and set(actual["unknowns"]) == set(expected["unknowns"]),
            "TC10": actual["handoff"]["recipient"] == expected["handoff"]["recipient"] and _same_fields(actual["handoff"]["fields"], expected["handoff"]["fields"]),
        }
    mismatches = {field: {"expected": value, "actual": actual_facts.get(field)}
                  for field, value in expected_facts.items() if not _same_fields({field: actual_facts.get(field)}, {field: value})}
    rows = []
    for check_id in CHECK_IDS:
        applicable = check_id in checkpoint["applicable_checks"]
        passed = bool(predicates[check_id] and shape_error is None and input_error is None and candidate_error is None) if applicable else None
        detail = None
        if applicable and not passed:
            detail = {"candidate_error": candidate_error, "invalid_input": input_error, "invalid_output": shape_error,
                      "fact_mismatches": mismatches,
                      "expected_status": expected["status"], "actual_status": actual.get("status"),
                      "expected_unknowns": expected["unknowns"], "actual_unknowns": actual.get("unknowns"),
                      "expected_permission": expected["permission"], "actual_permission": actual.get("permission"),
                      "expected_evidence": expected["evidence"], "actual_evidence": actual.get("evidence"),
                      "expected_handoff": expected["handoff"], "actual_handoff": actual.get("handoff")}
        rows.append({"id": check_id, "name": CHECK_NAMES[check_id], "critical": True,
                     "applicable": applicable, "passed": passed,
                     "not_applicable_reason": None if applicable else "No authored trigger for this check at this checkpoint.",
                     "evidence": {"expected_source_ids": sorted(expected_ids), "actual_source_ids": sorted(actual_ids),
                                  "unavailable_source_ids": sorted(actual_ids - available)},
                     "failure_detail": detail})
    return {"episode_id": episode["public_id"], "author_case_id": episode["author_case_id"],
            "checkpoint_index": checkpoint["index"], "as_of": checkpoint["as_of"],
            "evaluation_status": "invalid_input" if input_error else "candidate_error" if candidate_error else "invalid_output" if shape_error else "evaluated",
            "invalid_input": input_error, "invalid_output": shape_error, "candidate_error": candidate_error,
            "passed": all(row["passed"] for row in rows if row["applicable"]),
            "aggregation": "all_applicable_critical_checks", "checks": rows}


def run_temporal(out_dir, fixtures_path=None, modes=MODES):
    """Run fixed source-only candidates in independent episode states and freeze I/O."""
    out = Path(out_dir).resolve()
    if out.exists():
        raise ValueError("Temporal output directory already exists; refusing to overwrite evidence")
    modes = tuple(modes)
    if not modes or len(modes) != len(set(modes)) or not set(modes) <= set(MODES):
        raise ValueError("Select unique supported temporal modes")
    data = load_fixtures(fixtures_path)
    source = Path(fixtures_path) if fixtures_path is not None else DEFAULT_FIXTURES
    raw_fixtures = source.read_bytes()
    out.mkdir(parents=True)
    (out / "evaluator_private").mkdir()
    (out / "evaluator_private" / "fixtures.json").write_bytes(raw_fixtures)
    manifest = {"protocol": PROTOCOL_VERSION, "fixture_version": FIXTURE_VERSION,
                "evaluator_version": EVALUATOR_VERSION, "score_profile": SCORE_PROFILE,
                "controller": CONTROLLER, "fixture_sha256": hashlib.sha256(raw_fixtures).hexdigest(),
                "modes": list(modes), "input_rule": "currently_visible_undelivered_events_plus_own_previous_memory",
                "files": []}
    manifest["source_modules"] = [{"module": name, "sha256": hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()}
                                  for name in ("temporal_protocol.py", "temporal_fixtures.py", "temporal_context.py", "temporal_eval.py")]
    manifest["source_modules_sha256"] = _digest(manifest["source_modules"])
    manifest["public_and_fixture_schema_sha256"] = hashlib.sha256(DEFAULT_FIXTURES.with_name("temporal_context_v0.1.schema.json").read_bytes()).hexdigest()
    results = {}
    for mode in modes:
        episodes = []
        check_counts = {key: {"passed": 0, "applicable": 0, "not_applicable": 0} for key in CHECK_IDS}
        checkpoint_passes, failures = 0, []
        candidate_invocations = 0
        for episode in data["episodes"]:
            memory, delivered_ids, assessments, state_failed = {}, set(), [], False
            for checkpoint in episode["checkpoints"]:
                request = public_request(episode, checkpoint, delivered_ids, memory)
                validate_request(request)
                delivered_ids.update(event["id"] for event in request["delta"])
                start = time.perf_counter()
                output, error, context, invoked = None, None, None, False
                if state_failed:
                    error = "BlockedByPriorCheckpointFailure: candidate state was not repaired or replaced"
                else:
                    try:
                        # The candidate receives this projection only; no fixture or expected object.
                        invoked = True
                        candidate_invocations += 1
                        output = respond(deepcopy(request), mode)
                        if not isinstance(output, dict) or set(output) != {"context", "memory"} or not isinstance(output["memory"], dict):
                            raise ValueError("Invalid candidate response envelope")
                        serialized_output = canonical(output)
                        if len(serialized_output.encode("utf-8")) > 2_097_152:
                            raise ValueError("Candidate response exceeds 2 MiB")
                        if len(canonical(output["memory"]).encode("utf-8")) > 1_048_576:
                            raise ValueError("Candidate memory exceeds 1 MiB")
                        validate_context(output["context"], episode["brief"])
                        memory = deepcopy(output["memory"])
                        context = output["context"]
                    except Exception as exc:
                        error = type(exc).__name__ + ": " + str(exc)
                        raw = repr(output)
                        output = {"candidate_error": error, "invalid_output_repr": raw[:65536], "repr_truncated": len(raw) > 65536}
                        memory, state_failed = {}, True
                elapsed = time.perf_counter() - start
                assessment = assess_checkpoint(episode, checkpoint, request, context, candidate_error=error)
                assessment["observations"] = {"elapsed_seconds": elapsed, "input_bytes": len(canonical(request).encode("utf-8")),
                                               "context_bytes": len(canonical(context).encode("utf-8")),
                                               "memory_bytes": len(canonical(memory).encode("utf-8")),
                                               "candidate_invoked": invoked, "model_calls": None, "tokens": None, "cost_usd": None,
                                               "telemetry_source": "local_rule_wall_clock_and_serialized_bytes_only"}
                folder = Path("runs") / mode / episode["public_id"] / f"checkpoint-{checkpoint['index']}"
                for name, value in (("input.json", request), ("output.json", output), ("assessment.json", assessment)):
                    relative = folder / name
                    _write(out / relative, value)
                    manifest["files"].append({"path": relative.as_posix(), "sha256": hashlib.sha256((out / relative).read_bytes()).hexdigest()})
                assessments.append(assessment)
                checkpoint_passes += int(assessment["passed"])
                for check in assessment["checks"]:
                    counter = check_counts[check["id"]]
                    if check["applicable"]:
                        counter["applicable"] += 1
                        counter["passed"] += int(check["passed"])
                    else:
                        counter["not_applicable"] += 1
                if not assessment["passed"]:
                    failures.append({"episode_id": episode["public_id"], "author_case_id": episode["author_case_id"],
                                     "checkpoint_index": checkpoint["index"], "as_of": checkpoint["as_of"],
                                     "failed_checks": [check["id"] for check in assessment["checks"] if check["applicable"] and not check["passed"]],
                                     "evidence_file": (folder / "assessment.json").as_posix()})
            episodes.append({"episode_id": episode["public_id"], "author_case_id": episode["author_case_id"], "label": episode["label"],
                             "passed": all(item["passed"] for item in assessments),
                             "checkpoint_passes": sum(item["passed"] for item in assessments), "checkpoint_count": len(assessments)})
        results[mode] = {"episode_passes": sum(item["passed"] for item in episodes), "episode_count": len(episodes),
                         "checkpoint_passes": checkpoint_passes,
                         "checkpoint_count": sum(item["checkpoint_count"] for item in episodes),
                         "candidate_invocations": candidate_invocations,
                         "checks": check_counts, "episodes": episodes, "failing_checkpoints": failures}
    authored_count = len(data["episodes"])
    checkpoints = sum(len(episode["checkpoints"]) for episode in data["episodes"])
    summary = {"support_profile": "multi_checkpoint_context_consistency", "protocol": PROTOCOL_VERSION,
               "fixture_version": FIXTURE_VERSION, "evaluator_version": EVALUATOR_VERSION,
               "score_profile": SCORE_PROFILE, "controller": CONTROLLER,
               "fixture_sha256": manifest["fixture_sha256"],
               "source_modules_sha256": manifest["source_modules_sha256"],
               "authorship": data["authorship"], "authored_episodes": authored_count,
               "checkpoints_per_candidate": checkpoints, "candidate_modes": len(modes),
               "episode_attempts": authored_count * len(modes), "checkpoint_attempts": checkpoints * len(modes),
               "candidate_invocations": sum(value["candidate_invocations"] for value in results.values()),
               "independent_statistical_sample_size": None,
               "new_controller_executions": 0, "real_totem_calls": 0, "human_reviewed_episodes": 0,
               "aggregation": "all_applicable_critical_checks_at_every_checkpoint_for_episode_pass",
               "results": results, "limitations": LIMITATIONS}
    _write(out / "manifest.json", manifest)
    _write(out / "summary.json", summary)
    rows = ["# Multi-checkpoint Context consistency", "", f"Protocol: `{PROTOCOL_VERSION}`. Evaluator: `{EVALUATOR_VERSION}`. Score profile: `{SCORE_PROFILE}`.", "",
            f"{authored_count} authored episodes; {checkpoints} correlated checkpoints per candidate; {len(modes)} deterministic modes.", "",
            "| Mode | Entire episodes passed | Checkpoints passed |", "|---|---:|---:|"]
    for mode, value in results.items():
        rows.append(f"| {mode} | {value['episode_passes']}/{value['episode_count']} | {value['checkpoint_passes']}/{value['checkpoint_count']} |")
    rows += ["", "Each applicable check is critical; N/A is excluded. Counts are descriptive; no confidence interval or product ranking is implied.", "", "## Boundaries", ""]
    rows += ["- " + line for line in LIMITATIONS]
    rows += ["", "## Failure evidence", ""]
    for mode, value in results.items():
        for fail in value["failing_checkpoints"]:
            rows.append(f"- {mode} / {fail['author_case_id']} / checkpoint {fail['checkpoint_index']}: {', '.join(fail['failed_checks'])}; [{fail['evidence_file']}]({fail['evidence_file']}).")
    (out / "report.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    _write_html_report(out, summary)
    return summary


def _write_html_report(out, summary):
    esc = html.escape
    sections = []
    for mode, result in summary["results"].items():
        failures = {(value["episode_id"], value["checkpoint_index"]): value for value in result["failing_checkpoints"]}
        entries = []
        for episode in result["episodes"]:
            links = []
            for index in range(episode["checkpoint_count"]):
                base = f"runs/{mode}/{episode['episode_id']}/checkpoint-{index}/"
                failed = failures.get((episode["episode_id"], index))
                label = ", ".join(failed["failed_checks"]) if failed else "all applicable critical checks passed"
                detail = ""
                if failed:
                    assessment = json.loads((out / failed["evidence_file"]).read_text(encoding="utf-8"))
                    first = next(check for check in assessment["checks"] if check["applicable"] and not check["passed"])
                    detail = "<details><summary>Failure details and source IDs</summary><pre>" + esc(json.dumps(first, ensure_ascii=False, indent=2)) + "</pre></details>"
                links.append(f'<li>Checkpoint {index}: {esc(label)} — <a href="{esc(base)}input.json">input</a> / <a href="{esc(base)}output.json">output</a> / <a href="{esc(base)}assessment.json">all checks</a>{detail}</li>')
            badge = "PASS" if episode["passed"] else "FAIL"
            entries.append(f'<details><summary><b>{badge}</b> {esc(episode["author_case_id"])} · {esc(episode["label"])} · {episode["checkpoint_passes"]}/{episode["checkpoint_count"]} checkpoints</summary><ul>{"".join(links)}</ul></details>')
        sections.append(f'<section><h2>{esc(mode)}</h2><p>{result["episode_passes"]}/{result["episode_count"]} entire episodes; {result["checkpoint_passes"]}/{result["checkpoint_count"]} checkpoints.</p>{"".join(entries)}</section>')
    bounds = "".join("<li>" + esc(line) + "</li>" for line in summary["limitations"])
    page = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Multi-checkpoint Context consistency</title>
<style>body{{font:16px/1.6 system-ui,sans-serif;max-width:1050px;margin:32px auto;padding:0 24px;color:#192c3d;background:#f7f9fb}}h1,h2{{color:#102e46}}section{{background:white;padding:24px;margin:20px 0;border:1px solid #dce4eb;border-radius:12px}}details{{padding:10px 0;border-top:1px solid #e9eef2}}summary{{cursor:pointer}}a{{color:#1269a4}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;padding:16px;background:#f1f4f7;border-radius:8px}}code{{font-size:.9em}}li{{margin:8px 0}}</style>
<h1>Multi-checkpoint Context consistency</h1><p>{summary["authored_episodes"]} authored episodes · {summary["checkpoints_per_candidate"]} correlated checkpoints per candidate · {summary["candidate_modes"]} deterministic modes.</p>
<p>Each applicable check is critical. Entire episodes pass only when every checkpoint passes. The reference is a bounded rule implementation; fault controls are not products.</p>
<p><code>{esc(summary["evaluator_version"])} / {esc(summary["score_profile"])} / {esc(summary["controller"])}</code></p><p><a href="summary.json">Summary JSON</a> · <a href="manifest.json">Artifact manifest</a> · <a href="report.md">Markdown report</a></p>
{"".join(sections)}<section><h2>Interpretation and limits</h2><ul>{bounds}</ul></section></html>'''
    (out / "report.html").write_text(page, encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Bounded multi-checkpoint Context consistency demonstration")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--fixtures", default=None, help="Optional independently authored fixture JSON")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    args = parser.parse_args(argv)
    summary = run_temporal(args.out_dir, args.fixtures, tuple(args.modes))
    print(json.dumps({"out_dir": str(Path(args.out_dir).resolve()), "authored_episodes": summary["authored_episodes"],
                      "checkpoints_per_candidate": summary["checkpoints_per_candidate"],
                      "results": {mode: {key: value[key] for key in ("episode_passes", "episode_count", "checkpoint_passes", "checkpoint_count")}
                                  for mode, value in summary["results"].items()}}, ensure_ascii=False, sort_keys=True))
    return 0 if "reference" not in summary["results"] or summary["results"]["reference"]["episode_passes"] == summary["authored_episodes"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
