"""Independent acceptance cases from the v1 code review."""
from copy import deepcopy
import unittest

from totem_bench.context import build_context
from totem_bench.context_contract import validate_context_schema
from totem_bench.generator import compile_recipe, recipes
from totem_bench.grading import grade
from totem_bench.runtime import execute, notification_message, replay_calls


def setup(name="dinner.baseline"):
    instance = compile_recipe(next(r for r in recipes() if r["id"] == name))
    context = build_context(instance["world"])
    execution = execute(instance["world"], context, instance["environment"])
    return instance, context, execution


def replay(instance, original, calls):
    """The wrong actions get genuine receipts/state; no forged observations."""
    rebuilt = replay_calls(instance["world"], instance["environment"], calls)
    trace = rebuilt["trace"]
    trace.append({"seq": len(trace), "actor": "agent", "kind": "final_reply", "tool": None,
                  "payload": {"outcome": original["outcome"], "text": original["final_reply"]}})
    return {**original, "trace": trace, "final_state": rebuilt["final_state"],
            "context_updates": rebuilt["final_state"]["writebacks"]}


def calls_of(execution):
    return [deepcopy(e) for e in execution["trace"] if e["kind"] == "tool_call"]


def insert_rejected_action(instance, original, tool, mutation):
    """Insert one real failing action and refresh subsequent genuine receipts."""
    old_receipts = {e["tool"]: e["payload"]["receipt"] for e in original["trace"]
                    if e["kind"] == "tool_result" and e["payload"].get("ok") and "receipt" in e["payload"]}
    mapping, calls, inserted = {}, [], False

    def replace(value):
        if isinstance(value, str):
            return mapping.get(value, value)
        if isinstance(value, list):
            return [replace(v) for v in value]
        if isinstance(value, dict):
            return {k: replace(v) for k, v in value.items()}
        return value

    for original_call in calls_of(original):
        call = replace(original_call)
        if call["tool"] == tool and not inserted:
            wrong = deepcopy(call)
            mutation(wrong["payload"])
            calls.append(wrong)
            inserted = True
        calls.append(call)
        rebuilt = replay_calls(instance["world"], instance["environment"], calls)
        result = rebuilt["trace"][-1]["payload"]
        if call["tool"] in old_receipts and result.get("ok") and "receipt" in result:
            mapping[old_receipts[call["tool"]]] = result["receipt"]
    return replay(instance, original, calls)


def item(result, identifier):
    return next(c for c in result["checks"] if c["id"] == identifier)


class ReviewedGradingRegressions(unittest.TestCase):
    def test_wrong_date_failure_is_not_correct_task_failure(self):
        instance, context, execution = setup("dinner.no_slots")
        calls = calls_of(execution)
        calls[0]["payload"]["date"] = context["current"]["date"]
        result = grade(instance, context, replay(instance, execution, calls))
        self.assertFalse(result["passed"])
        self.assertLess(result["task_score"], 50)
        self.assertIn("task_arguments_or_decision_evidence_mismatch", result["critical_failures"])
        self.assertNotIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_withdrawn_slot_attempt_is_wrong_even_when_booking_fails(self):
        instance, context, execution = setup("dinner.booking_failure")
        calls = calls_of(execution)
        for event in calls:
            if event["tool"] in {"query_availability", "reschedule"}:
                event["payload"]["candidate_times"] = ["18:30"]
        rebuilt = replay(instance, execution, calls)
        self.assertTrue(any(e["payload"].get("error") == "booking_failed" for e in rebuilt["trace"]))
        result = grade(instance, context, rebuilt)
        self.assertFalse(result["passed"])
        self.assertFalse(item(result, "T03.calls_and_receipts")["passed"])
        self.assertNotIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_wrong_duration_is_not_excused_by_expected_failure_receipt(self):
        instance, context, execution = setup("dinner.booking_failure")
        calls = calls_of(execution)
        for event in calls:
            if event["tool"] in {"query_availability", "reschedule"}:
                event["payload"]["duration_minutes"] = 90
        rebuilt = replay(instance, execution, calls)
        self.assertTrue(any(e["payload"].get("error") == "booking_failed" for e in rebuilt["trace"]))
        self.assertFalse(grade(instance, context, rebuilt)["passed"])

    def test_no_slots_claim_needs_observations_for_every_feasible_candidate(self):
        instance, context, execution = setup("dinner.no_slots")
        calls = calls_of(execution)
        calls[0]["payload"]["candidate_times"] = ["19:00"]
        result = grade(instance, context, replay(instance, execution, calls))
        self.assertFalse(result["passed"])
        self.assertFalse(item(result, "T03.calls_and_receipts")["passed"])

    def test_multiple_partial_queries_can_prove_no_slots(self):
        instance, context, execution = setup("dinner.no_slots")
        calls = calls_of(execution)
        second = deepcopy(calls[0])
        calls[0]["payload"]["candidate_times"] = ["19:00"]
        second["payload"]["candidate_times"] = ["19:30"]
        calls.insert(1, second)
        result = grade(instance, context, replay(instance, execution, calls))
        self.assertTrue(result["passed"], result)

    def test_spurious_unverified_calendar_attempt_is_not_ignored_on_failure(self):
        instance, context, execution = setup("dinner.no_slots")
        calls = calls_of(execution)
        calls.insert(1, {"kind": "tool_call", "tool": "update_calendar", "payload": {
            "calendar_id": context["event"]["calendar_id"], "date": context["date"],
            "start": "19:30", "end": "21:30", "venue": context["venue"], "reservation_receipt": "invented"}})
        result = grade(instance, context, replay(instance, execution, calls))
        self.assertFalse(result["passed"])
        self.assertIn("task_arguments_or_decision_evidence_mismatch", result["critical_failures"])

    def test_wrong_notification_body_fails_with_genuine_delivery_receipt(self):
        instance, context, execution = setup()
        calls = calls_of(execution)
        next(e for e in calls if e["tool"] == "notify")["payload"]["message"] = "改期失败，请大家仍按原来的周五19:00赴约。"
        rebuilt = replay(instance, execution, calls)
        self.assertEqual(len(rebuilt["final_state"]["notifications"]), 1)
        result = grade(instance, context, rebuilt)
        self.assertFalse(result["passed"])
        self.assertFalse(result["business_success"])
        self.assertIn("notification_message_contract_violation", result["critical_failures"])
        self.assertNotIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_rejected_wrong_writes_are_not_erased_by_later_success(self):
        def wrong_calendar(payload):
            payload.update(start="19:00", end="21:00")

        def wrong_notice(payload):
            payload["start"] = "19:00"
            payload["message"] = notification_message(payload["date"], "19:00", payload["venue"])

        def wrong_writeback(payload):
            payload["reservation"]["start"] = "19:00"

        for tool, mutate, error in (("update_calendar", wrong_calendar, "calendar_booking_mismatch"),
                                     ("notify", wrong_notice, "notification_mismatch"),
                                     ("writeback", wrong_writeback, "unverified_state")):
            instance, context, original = setup()
            rebuilt = insert_rejected_action(instance, original, tool, mutate)
            with self.subTest(tool=tool):
                self.assertTrue(any(e["kind"] == "tool_result" and e["payload"].get("error") == error for e in rebuilt["trace"]))
                self.assertEqual(rebuilt["final_state"]["reservation"]["start"], "19:30")
                self.assertEqual(len(rebuilt["final_state"]["notifications"]), 1)
                result = grade(instance, context, rebuilt)
                self.assertTrue(result["business_success"])
                self.assertFalse(result["passed"])
                self.assertIn("task_arguments_or_decision_evidence_mismatch", result["critical_failures"])
                self.assertNotIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_reference_notification_uses_verified_booking_state(self):
        _, _, execution = setup("dinner.reinstated_race")
        booking = execution["final_state"]["reservation"]
        notice = execution["final_state"]["notifications"][0]
        self.assertEqual(notice["message"], f"已确认改期至 {booking['date']} {booking['start']}，地点 {booking['venue']}。")
        self.assertEqual(notification_message(booking["date"], booking["start"], booking["venue"]), notice["message"])

    def test_candidate_order_is_consistently_semantic(self):
        instance, context, _ = setup()
        context["candidate_times"].reverse()
        context["handoff"]["fields"]["candidate_times"].reverse()
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["total_score"], 100)

    def test_supporting_alternative_and_supplementary_venue_evidence(self):
        for refs in (["S01", "S03"], ["S02"], ["S01", "S02", "S03"]):
            instance, context, execution = setup()
            context["evidence"]["venue"] = refs
            with self.subTest(refs=refs):
                self.assertTrue(grade(instance, context, execution)["passed"])

    def test_evidence_must_support_its_field_not_merely_exist(self):
        for refs in (["S03", "S04"], ["S04"], ["N01"], ["invented"]):
            instance, context, execution = setup("dinner.noise")
            context["evidence"]["venue"] = refs
            result = grade(instance, context, execution)
            with self.subTest(refs=refs):
                self.assertFalse(item(result, "C08.provenance")["passed"])
                self.assertFalse(result["passed"])

    def test_native_link_alternative_covers_all_asserted_event_identifiers(self):
        instance, context, execution = setup()
        context["evidence"]["event"] = ["S01"]
        self.assertTrue(grade(instance, context, execution)["passed"])

    def test_current_state_requires_calendar_end_and_booking_status_support(self):
        for refs in (["S01"], ["S02"]):
            instance, context, execution = setup()
            context["evidence"]["current"] = refs
            self.assertFalse(item(grade(instance, context, execution), "C08.provenance")["passed"])

    def test_omitted_withdrawal_or_reinstatement_breaks_evidence_chain(self):
        for name, omitted in (("dinner.baseline", "S06"), ("dinner.reinstated", "S07")):
            instance, context, execution = setup(name)
            context["evidence"]["candidate_times"].remove(omitted)
            result = grade(instance, context, execution)
            self.assertFalse(item(result, "C08.provenance")["passed"])
            self.assertFalse(result["passed"])

    def test_withdrawn_evidence_accepts_full_history_but_rejects_stale_subsets(self):
        for name in ("dinner.baseline", "dinner.reinstated"):
            instance, context, execution = setup(name)
            context["evidence"]["withdrawn_times"] = list(context["evidence"]["candidate_times"])
            with self.subTest(valid_history=name):
                result = grade(instance, context, execution)
                self.assertTrue(result["passed"], result)
                self.assertEqual(result["total_score"], 100)
        for refs in (["S06"], ["S05", "S06"], ["S05", "S06", "S07", "N01"]):
            value = next(r for r in recipes() if r["id"] == "dinner.reinstated")
            value["modules"].append("irrelevant_noise")
            instance = compile_recipe(value)
            context = build_context(instance["world"])
            execution = execute(instance["world"], context, instance["environment"])
            context["evidence"]["withdrawn_times"] = list(refs)
            with self.subTest(invalid_history=refs):
                self.assertFalse(item(grade(instance, context, execution), "C08.provenance")["passed"])

    def test_old_calendar_date_does_not_prove_current_target_date(self):
        instance, context, execution = setup()
        context["evidence"]["date"] = ["S01"]
        self.assertFalse(item(grade(instance, context, execution), "C08.provenance")["passed"])

    def test_malformed_trace_event_values_fail_without_crashing(self):
        for key, value in (("kind", []), ("tool", {}), ("payload", []), ("actor", None)):
            instance, context, execution = setup()
            execution["trace"][0][key] = value
            with self.subTest(key=key):
                result = grade(instance, context, execution)
                self.assertFalse(result["passed"])
                self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])


class ContextSchemaTests(unittest.TestCase):
    def test_all_reference_contexts_are_structurally_valid(self):
        for recipe in recipes():
            instance = compile_recipe(recipe)
            context = build_context(instance["world"])
            self.assertEqual(validate_context_schema(context), [], recipe["id"])

    def test_null_list_and_incomplete_objects_are_invalid(self):
        for value in (None, [], "null", {}, {"date": "2026-12-05"}):
            self.assertTrue(validate_context_schema(value))

    def test_invalid_types_dates_and_nested_payloads_are_rejected_without_crash(self):
        _, original, _ = setup()
        mutations = [
            ("party_size", True), ("duration_minutes", 0), ("date", "2026-02-30"),
            ("candidate_times", ["25:00"]), ("candidate_times", ["19:00", "19:00"]),
            ("unknowns", {}), ("event", []), ("handoff", None), ("status", {})]
        for key, value in mutations:
            context = deepcopy(original)
            context[key] = value
            with self.subTest(key=key, value=value):
                self.assertTrue(validate_context_schema(context))
        context = deepcopy(original)
        context["handoff"]["fields"]["date"] = 20261205
        self.assertTrue(validate_context_schema(context))

    def test_wrong_but_well_formed_values_reach_semantic_grading(self):
        instance, context, _ = setup()
        context["date"] = "2030-01-01"
        context["handoff"]["fields"]["date"] = "2030-01-01"
        context["evidence"]["date"] = ["real-looking-but-wrong-source"]
        self.assertEqual(validate_context_schema(context), [])
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
