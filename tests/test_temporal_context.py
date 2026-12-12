"""Temporal invariants, independent gold, fault detection and malformed I/O."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from totem_bench.temporal_context import respond
from totem_bench.temporal_eval import assess_checkpoint, run_temporal
from totem_bench.temporal_fixtures import DEFAULT_FIXTURES, load_fixtures, public_request, validate_fixtures
from totem_bench.temporal_protocol import canonical, validate_context, validate_request


class TemporalContextTests(unittest.TestCase):
    def setUp(self):
        self.data = load_fixtures()

    def episode(self, number):
        return self.data["episodes"][number - 1]

    def play(self, number, mode="reference"):
        episode = self.episode(number)
        memory, delivered, rows = {}, set(), []
        for checkpoint in episode["checkpoints"]:
            request = public_request(episode, checkpoint, delivered, memory)
            output = respond(request, mode)
            assessment = assess_checkpoint(episode, checkpoint, request, output["context"])
            delivered.update(event["id"] for event in request["delta"])
            memory = output["memory"]
            rows.append((request, output, assessment))
        return rows

    def first_request(self, number=1):
        episode = self.episode(number)
        return public_request(episode, episode["checkpoints"][0], set(), {})

    def test_frozen_authored_cases_and_negative_controls(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "run"
            summary = run_temporal(root)
            self.assertEqual((summary["authored_episodes"], summary["checkpoints_per_candidate"]), (10, 30))
            self.assertEqual((summary["episode_attempts"], summary["checkpoint_attempts"], summary["candidate_invocations"]), (40, 120, 120))
            self.assertIsNone(summary["independent_statistical_sample_size"])
            self.assertEqual(summary["new_controller_executions"], 0)
            self.assertEqual(summary["real_totem_calls"], 0)
            self.assertEqual(summary["results"]["reference"]["episode_passes"], 10)
            for mode in ("stale_only", "arrival_order", "permission_blind"):
                self.assertLess(summary["results"][mode]["episode_passes"], 10)
            arrivals = summary["results"]["arrival_order"]["failing_checkpoints"]
            self.assertEqual({row["author_case_id"] for row in arrivals}, {"T04", "T07"})
            self.assertEqual({row["checkpoint_index"] for row in arrivals}, {2})
            self.assertEqual({row["author_case_id"] for row in summary["results"]["permission_blind"]["failing_checkpoints"]}, {"T06"})
            manifest = json.loads((root / "manifest.json").read_text())
            for item in manifest["files"]:
                self.assertEqual(hashlib.sha256((root / item["path"]).read_bytes()).hexdigest(), item["sha256"])
            self.assertTrue((root / "report.html").is_file())
            self.assertIn("Failure details and source IDs", (root / "report.html").read_text())
            for mode in summary["results"]:
                first = json.loads((root / "runs" / mode / "episode-001/checkpoint-0/input.json").read_text())
                self.assertEqual(first["memory"], {})
            with self.assertRaisesRegex(ValueError, "refusing to overwrite"):
                run_temporal(root)

    def test_late_capture_and_future_occurrence_pass_separate_time_gates(self):
        late = self.play(4)
        future = self.play(5)
        for index in (0, 1):
            self.assertNotIn("proposal-late", {event["id"] for event in late[index][0]["delta"]})
            self.assertNotIn("other-date-2", {event["id"] for event in future[index][0]["delta"]})
        self.assertIn("proposal-late", {event["id"] for event in late[2][0]["delta"]})
        self.assertIn("other-date-2", {event["id"] for event in future[2][0]["delta"]})
        self.assertEqual(late[2][1]["context"]["facts"]["candidate_times"], ["18:00"])
        self.assertEqual(future[2][1]["context"]["facts"]["date"], "2026-12-10")

    def test_actual_incremental_input_and_self_owned_memory(self):
        rows = self.play(3)
        self.assertEqual({event["id"] for event in rows[1][0]["delta"]}, {"duration-1"})
        self.assertEqual(rows[1][0]["memory"], rows[0][1]["memory"])
        self.assertEqual(rows[2][0]["memory"], rows[1][1]["memory"])
        self.assertEqual(rows[2][1]["context"]["facts"]["venue"], "Maple Room")
        request = deepcopy(rows[1][0])
        request["memory"]["episode_id"] = "another-episode"
        with self.assertRaisesRegex(ValueError, "episode/protocol"):
            respond(request)

    def test_gold_mutation_cannot_change_candidate_input_or_output(self):
        original = self.episode(2)
        changed = deepcopy(original)
        changed["checkpoints"][0]["expected"]["facts"]["date"] = "2099-01-01"
        changed["label"] = "PRIVATE_AUTHOR_LABEL"
        original_request = public_request(original, original["checkpoints"][0], set(), {})
        changed_request = public_request(changed, changed["checkpoints"][0], set(), {})
        self.assertEqual(original_request, changed_request)
        self.assertEqual(respond(original_request), respond(changed_request))
        text = canonical(changed_request)
        for hidden in ("expected", "applicable_checks", "stable_fields", "focus_fields", "PRIVATE_AUTHOR_LABEL"):
            self.assertNotIn(hidden, text)

    def test_no_gold_or_fixture_import_in_candidate(self):
        source = Path(__file__).resolve().parents[1] / "totem_bench/temporal_context.py"
        import ast
        tree = ast.parse(source.read_text())
        imported = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        self.assertFalse(any("fixture" in value or "eval" in value for value in imported))

    def test_reject_premature_delivery_and_naive_clock(self):
        request = self.first_request(4)
        request["delta"].append(deepcopy(self.episode(4)["events"][-1]))
        with self.assertRaisesRegex(ValueError, "before occurred_at/captured_at"):
            validate_request(request)
        request = self.first_request()
        request["as_of"] = "2026-12-04T10:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            validate_request(request)

    def test_reject_immutable_id_rewrite_and_same_revision_conflict(self):
        rows = self.play(1)
        request = deepcopy(rows[1][0])
        changed = deepcopy(request["memory"]["events"][0])
        changed["payload"]["values"]["venue"] = "Another Venue"
        request["delta"].append(changed)
        with self.assertRaisesRegex(ValueError, "immutable event ID"):
            respond(request)
        data = deepcopy(self.data)
        late = data["episodes"][6]["events"][-1]
        late["payload"]["amount_cents"] = 12345
        with self.assertRaisesRegex(ValueError, "same-revision"):
            validate_fixtures(data)

    def test_unknown_date_and_missing_permission_are_not_invented(self):
        context = self.play(5)[0][1]["context"]
        self.assertIsNone(context["facts"]["date"])
        self.assertEqual(context["status"], "needs_clarification")
        self.assertIn("date", context["unknowns"])
        request = self.first_request()
        request["delta"] = [event for event in request["delta"] if event["kind"] != "permission"]
        context = respond(request)["context"]
        self.assertEqual(context["permission"], {"state": "unknown", "allowed_actions": [], "evidence": []})
        self.assertEqual(context["status"], "blocked_by_permission")
        self.assertIn("permission", context["unknowns"])

    def test_permission_not_yet_effective_then_granted_then_expired(self):
        request = self.first_request()
        grant = next(event for event in request["delta"] if event["kind"] == "permission")
        grant["payload"]["effective_from"] = "2026-12-04T10:10:00+08:00"
        grant["payload"]["expires_at"] = "2026-12-04T10:20:00+08:00"
        output = respond(request)
        self.assertEqual(output["context"]["permission"]["state"], "unknown")
        for index, clock, state in ((1, "10:10", "granted"), (2, "10:20", "unknown")):
            request.update(checkpoint_index=index, as_of=f"2026-12-04T{clock}:00+08:00", delta=[], memory=output["memory"])
            output = respond(request)
            self.assertEqual(output["context"]["permission"]["state"], state)
        self.assertEqual(output["context"]["status"], "blocked_by_permission")
        self.assertEqual(output["context"]["permission"]["allowed_actions"], [])

    def test_permission_requires_matching_target_recipient_and_purpose(self):
        for key in ("target_id", "recipient", "purpose"):
            with self.subTest(scope=key):
                request = self.first_request()
                grant = next(event for event in request["delta"] if event["kind"] == "permission")
                grant["payload"]["scope"][key] = "wrong-scope"
                context = respond(request)["context"]
                self.assertEqual(context["permission"]["state"], "unknown")
                self.assertEqual(context["status"], "blocked_by_permission")

    def test_permission_revoke_regrant_have_current_evidence(self):
        contexts = [row[1]["context"] for row in self.play(6)]
        self.assertEqual([context["permission"]["state"] for context in contexts], ["granted", "revoked", "granted"])
        self.assertEqual([context["permission"]["evidence"] for context in contexts], [["grant-0"], ["revoke-1"], ["grant-2"]])
        self.assertEqual(contexts[1]["status"], "blocked_by_permission")

    def test_equal_priority_permission_conflicts_rejected_independent_of_ids(self):
        for source_id in ("a-revoke", "z-revoke"):
            with self.subTest(source_id=source_id):
                request = self.first_request()
                revoke = deepcopy(next(event for event in request["delta"] if event["kind"] == "permission"))
                revoke["id"], revoke["payload"]["decision"] = source_id, "revoke"
                request["delta"].append(revoke)
                for operation in (validate_request, respond):
                    with self.assertRaisesRegex(ValueError, "conflicting permissions"):
                        operation(request)
                data = deepcopy(self.data)
                data["episodes"][0]["events"].append(revoke)
                with self.assertRaisesRegex(ValueError, "conflicting permissions"):
                    validate_fixtures(data)

    def test_permission_conflicts_across_memory_and_new_delivery_rejected(self):
        first = self.first_request()
        output = respond(first)
        revoke = deepcopy(next(event for event in first["delta"] if event["kind"] == "permission"))
        revoke["id"], revoke["payload"]["decision"] = "a-revoke-later-delivery", "revoke"
        second = deepcopy(first)
        second.update(checkpoint_index=1, as_of="2026-12-04T10:10:00+08:00", delta=[revoke], memory=output["memory"])
        validate_request(second)  # The single delta has no internal conflict.
        with self.assertRaisesRegex(ValueError, "conflicting permissions"):
            respond(second)

    def test_equivalent_permission_redelivery_ignores_id_action_order_and_offset_spelling(self):
        request = self.first_request()
        original = next(event for event in request["delta"] if event["kind"] == "permission")
        original["payload"]["actions"] = ["reschedule", "notify"]
        duplicate = deepcopy(original)
        duplicate["id"] = "z-equivalent-permission"
        duplicate["payload"]["actions"].reverse()
        for key in ("occurred_at", "captured_at"):
            duplicate[key] = "2026-12-04T01:00:00Z"
        duplicate["payload"]["effective_from"] = "2026-12-04T01:00:00Z"
        request["delta"].append(duplicate)
        validate_request(request)
        context = respond(request)["context"]
        self.assertEqual(context["permission"]["state"], "granted")
        self.assertEqual(set(context["permission"]["allowed_actions"]), {"reschedule", "notify"})

    def test_required_fields_fixed_profile_and_missing_policy_remains_unknown(self):
        request = self.first_request(7)
        subset = deepcopy(request)
        subset["brief"]["required_fields"].remove("policy_limit_cents")
        subset["delta"] = [event for event in subset["delta"] if event["kind"] != "policy"]
        with self.assertRaisesRegex(ValueError, "fixed domain required_fields"):
            validate_request(subset)
        with self.assertRaisesRegex(ValueError, "fixed domain required_fields"):
            respond(subset)
        data = deepcopy(self.data)
        data["episodes"][6]["brief"]["required_fields"].remove("policy_limit_cents")
        with self.assertRaisesRegex(ValueError, "fixed domain required_fields"):
            validate_fixtures(data)
        request["brief"]["required_fields"].reverse()
        request["delta"] = [event for event in request["delta"] if event["kind"] != "policy"]
        context = respond(request)["context"]
        self.assertEqual(context["status"], "needs_clarification")
        self.assertIsNone(context["facts"]["policy_limit_cents"])
        self.assertIn("policy_limit_cents", context["unknowns"])

    def test_policy_visibility_does_not_imply_expense_date_applicability(self):
        contexts = [row[1]["context"] for row in self.play(9)]
        self.assertEqual([context["facts"]["policy_limit_cents"] for context in contexts], [50000, 50000, 40000])
        self.assertEqual([context["status"] for context in contexts], ["ready", "ready", "policy_violation"])

    def test_equivalent_order_and_duplicate_receipt_evidence_are_accepted(self):
        episode = self.episode(8)
        request, output, _ = self.play(8)[2]
        context = deepcopy(output["context"])
        for container in (context["facts"], context["handoff"]["fields"]):
            container["required_receipt_ids"].reverse()
            container["items"].reverse()
        for key in ("items", "total_cents"):
            context["evidence"][key] = ["receipt-b-duplicate", "receipt-a"]
        self.assertTrue(assess_checkpoint(episode, episode["checkpoints"][2], request, context)["passed"])
        episode = self.episode(1)
        request, output, _ = self.play(1)[0]
        context = deepcopy(output["context"])
        context["facts"]["candidate_times"].reverse()
        context["handoff"]["fields"]["candidate_times"].reverse()
        self.assertTrue(assess_checkpoint(episode, episode["checkpoints"][0], request, context)["passed"])

    def test_current_fact_with_relevant_earlier_change_evidence_is_accepted(self):
        episode = self.episode(3)
        request, output, _ = self.play(3)[1]
        for sources in (["duration-1"], ["facts-0", "duration-1"], ["duration-1", "facts-0"]):
            with self.subTest(sources=sources):
                context = deepcopy(output["context"])
                context["evidence"]["duration_minutes"] = sources
                self.assertTrue(assess_checkpoint(episode, episode["checkpoints"][1], request, context)["passed"])

    def test_fact_history_cannot_replace_current_support_or_admit_unrelated_sources(self):
        episode = self.episode(3)
        request, output, _ = self.play(3)[2]
        variants = [(["facts-0"], 90), (["facts-0", "duration-1"], 60),
                    (["duration-1", "people-2"], 90), (["duration-1", "unknown-source"], 90)]
        for sources, value in variants:
            with self.subTest(sources=sources, value=value):
                context = deepcopy(output["context"])
                context["facts"]["duration_minutes"] = value
                context["evidence"]["duration_minutes"] = sources
                assessment = assess_checkpoint(episode, episode["checkpoints"][2], request, context)
                self.assertFalse(assessment["passed"])
                self.assertFalse(next(row for row in assessment["checks"] if row["id"] == "TC08")["passed"])
        for number, field, extra in ((5, "date", "other-date-2"), (9, "policy_limit_cents", "policy-future"),
                                     (10, "items", "other-report-1"), (10, "total_cents", "private-note-2")):
            episode = self.episode(number)
            request, output, _ = self.play(number)[2]
            context = deepcopy(output["context"])
            context["evidence"][field].append(extra)
            assessment = assess_checkpoint(episode, episode["checkpoints"][2], request, context)
            self.assertFalse(assessment["passed"])
            self.assertFalse(next(row for row in assessment["checks"] if row["id"] == "TC08")["passed"])

    def test_malformed_outputs_fail_instead_of_raising(self):
        episode, request = self.episode(1), self.first_request()
        good = respond(request)["context"]
        for field in ("evidence", "unknowns", "permission", "facts", "handoff", "status"):
            with self.subTest(field=field):
                bad = deepcopy(good)
                if field == "evidence":
                    bad[field]["date"] = [{"id": "facts-0"}]
                else:
                    bad[field] = [{"unhashable": True}]
                assessment = assess_checkpoint(episode, episode["checkpoints"][0], request, bad)
                self.assertFalse(assessment["passed"])
                self.assertEqual(assessment["evaluation_status"], "invalid_output")
                self.assertTrue(all(not row["passed"] for row in assessment["checks"] if row["applicable"]))

    def test_request_must_bind_to_frozen_episode_checkpoint_and_exact_delta(self):
        episode, good = self.episode(1), self.first_request()
        context = respond(good)["context"]
        for mutation in ("episode_id", "checkpoint_index", "as_of", "brief", "source_content", "future_delta"):
            with self.subTest(mutation=mutation):
                request = deepcopy(good)
                if mutation == "episode_id": request["episode_id"] = "wrong-episode"
                elif mutation == "checkpoint_index": request["checkpoint_index"] = 99
                elif mutation == "as_of": request["as_of"] = "2026-12-04T11:00:00+08:00"
                elif mutation == "brief": request["brief"]["purpose"] = "wrong-purpose"
                elif mutation == "source_content": request["delta"][0]["payload"]["values"]["venue"] = "Wrong Venue"
                else:
                    request["as_of"] = episode["checkpoints"][2]["as_of"]
                    request["delta"] = deepcopy(episode["events"])
                assessment = assess_checkpoint(episode, episode["checkpoints"][0], request, context)
                self.assertFalse(assessment["passed"])
                self.assertEqual(assessment["evaluation_status"], "invalid_input")

    def test_forged_future_source_and_stale_grounding_are_rejected(self):
        episode = self.episode(2)
        request, output, _ = self.play(2)[1]
        for source, check_id in (("not-visible-source", "TC01"), ("facts-0", "TC08")):
            context = deepcopy(output["context"])
            context["evidence"]["date"] = [source]
            assessment = assess_checkpoint(episode, episode["checkpoints"][1], request, context)
            self.assertFalse(next(row for row in assessment["checks"] if row["id"] == check_id)["passed"])

    def test_handoff_private_note_extra_keys_and_boolean_amount_rejected(self):
        request, output, _ = self.play(10)[2]
        self.assertNotIn("PRIVATE_NOTE_TOKEN_Q7", canonical(output["context"]))
        context = deepcopy(output["context"])
        context["handoff"]["fields"]["private_reason"] = "PRIVATE_NOTE_TOKEN_Q7"
        assessment = assess_checkpoint(self.episode(10), self.episode(10)["checkpoints"][2], request, context)
        self.assertFalse(assessment["passed"])
        context = deepcopy(output["context"])
        context["facts"]["total_cents"] = True
        with self.assertRaises(ValueError):
            validate_context(context, self.episode(10)["brief"])

    def test_no_na_as_pass_and_core_checks_cannot_be_removed(self):
        _, _, assessment = self.play(1)[0]
        for check in assessment["checks"]:
            if not check["applicable"]:
                self.assertIsNone(check["passed"])
                self.assertIsNotNone(check["not_applicable_reason"])
        data = deepcopy(self.data)
        data["episodes"][0]["checkpoints"][0]["applicable_checks"] = []
        with self.assertRaisesRegex(ValueError, "mandatory critical"):
            validate_fixtures(data)

    def test_fixture_ids_cannot_escape_output_directory_and_boolean_index_is_invalid(self):
        data = deepcopy(self.data)
        data["episodes"][0]["public_id"] = "../../elsewhere"
        with self.assertRaisesRegex(ValueError, "path-safe"):
            validate_fixtures(data)
        data = deepcopy(self.data)
        data["episodes"][0]["checkpoints"][1]["index"] = True
        with self.assertRaisesRegex(ValueError, "contiguous"):
            validate_fixtures(data)

    def test_invalid_json_or_oversized_memory_are_retained_and_never_repaired(self):
        for malformed in ("nan", "large", "invalid_context"):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as temp:
                data = deepcopy(self.data)
                data["episodes"] = [data["episodes"][0]]
                fixture = Path(temp) / "fixture.json"
                fixture.write_text(json.dumps(data), encoding="utf-8")
                def bad_candidate(request, mode):
                    output = respond(request, mode)
                    if malformed == "nan": output["memory"]["poison"] = float("nan")
                    elif malformed == "large": output["memory"]["poison"] = "x" * 1_048_577
                    else: output["context"]["unknowns"] = [{"not": "a string"}]
                    return output
                with patch("totem_bench.temporal_eval.respond", side_effect=bad_candidate) as called:
                    summary = run_temporal(Path(temp) / "out", fixture, modes=("reference",))
                self.assertEqual(called.call_count, 1)
                self.assertEqual(summary["candidate_invocations"], 1)
                self.assertEqual(summary["checkpoint_attempts"], 3)
                self.assertEqual(summary["results"]["reference"]["checkpoint_passes"], 0)
                root = Path(temp) / "out/runs/reference/episode-001"
                for index in (1, 2):
                    assessment = json.loads((root / f"checkpoint-{index}/assessment.json").read_text())
                    self.assertIn("BlockedByPriorCheckpointFailure", assessment["candidate_error"])
                    self.assertFalse(assessment["observations"]["candidate_invoked"])
                first = json.loads((root / "checkpoint-0/output.json").read_text())
                self.assertIn("invalid_output_repr", first)

    def test_packaged_schema_declares_public_and_private_boundaries(self):
        schema = json.loads(DEFAULT_FIXTURES.with_name("temporal_context_v0.1.schema.json").read_text())
        self.assertEqual(schema["$defs"]["request"]["properties"]["protocol"]["const"], "temporal_context_v0.1")
        self.assertNotIn("expected", schema["$defs"]["request"]["properties"])
        self.assertFalse(schema["$defs"]["request"]["additionalProperties"])
        self.assertIn("expected", schema["$defs"]["checkpoint"]["properties"])


if __name__ == "__main__":
    unittest.main()
