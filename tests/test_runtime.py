import copy
import unittest
from unittest.mock import patch

from totem_bench.context import build_context
from totem_bench.generator import compile_recipe, recipes
from totem_bench import runtime


def instance(name="dinner.baseline", seed=0):
    return compile_recipe(next(r for r in recipes() if r["id"] == name), seed)


def run(name="dinner.baseline"):
    value = instance(name)
    context = build_context(value["world"])
    return value, context, runtime.execute(value["world"], context, value["environment"])


class ContextAndRuntimeTests(unittest.TestCase):
    def test_reference_matches_independent_gold_across_variants_and_seeds(self):
        for recipe in recipes():
            for seed in (0, 1, 7):
                with self.subTest(recipe=recipe["id"], seed=seed):
                    value = compile_recipe(recipe, seed)
                    context = build_context(value["world"])
                    self.assertEqual(context, value["gold"]["context"])
                    result = runtime.execute(value["world"], context, value["environment"])
                    self.assertEqual(result["outcome"], value["gold"]["outcome"])
                    if result["outcome"] == "completed":
                        self.assertEqual(result["final_state"]["reservation"]["start"], value["gold"]["selected_time"])

    def test_reference_filters_other_threads_and_future_capture_or_occurrence(self):
        baseline = instance()
        expected = build_context(baseline["world"])
        self.assertEqual(build_context(instance("dinner.noise")["world"]), expected)
        for field in ("captured_at", "occurred_at"):
            world = copy.deepcopy(baseline["world"])
            record = copy.deepcopy(world["records"][-1])
            record["id"] = "FUTURE"
            record[field] = "2027-01-01T12:00:00+08:00"
            record["payload"]["text"] = "重新确认 18:30，该时段也可接受。"
            world["records"].append(record)
            with self.subTest(field=field):
                self.assertEqual(build_context(world), expected)
        baseline["world"]["records"].reverse()
        self.assertEqual(build_context(baseline["world"]), expected)

    def test_inventory_cannot_change_prequery_context(self):
        base, flip = instance(), instance("dinner.availability_flip")
        a, b = build_context(base["world"]), build_context(flip["world"])
        self.assertEqual(a, b)
        self.assertEqual(a["unknowns"], ["availability"])
        first = runtime.execute(base["world"], a, base["environment"])
        second = runtime.execute(flip["world"], b, flip["environment"])
        self.assertEqual(first["final_state"]["reservation"]["start"], "19:30")
        self.assertEqual(second["final_state"]["reservation"]["start"], "19:00")

    def test_withdrawal_then_reinstatement_tracks_current_status_and_provenance(self):
        value, context, result = run("dinner.reinstated")
        self.assertEqual(context["candidate_times"], ["18:30", "19:00", "19:30"])
        self.assertEqual(context["withdrawn_times"], [])
        self.assertEqual(context["evidence"]["candidate_times"], ["S05", "S06", "S07"])
        self.assertEqual(result["final_state"]["reservation"]["start"], "18:30")

    def test_runtime_uses_fresh_private_state_and_leaves_all_inputs_unchanged(self):
        value = instance("dinner.race_loss")
        context = build_context(value["world"])
        original_value, original_context = copy.deepcopy(value), copy.deepcopy(context)
        first = runtime.execute(value["world"], context, value["environment"])
        second = runtime.execute(value["world"], context, value["environment"])
        self.assertEqual(first, second)
        self.assertEqual(value, original_value)
        self.assertEqual(context, original_context)
        first["final_state"]["reservation"]["date"] = "corrupt"
        self.assertNotEqual(first, second)
        self.assertEqual(value, original_value)

    def test_missing_information_and_permissions_stop_before_calls(self):
        for name, outcome in (("dinner.missing_date", "needs_clarification"),
                              ("dinner.read_only", "blocked_by_permission"),
                              ("dinner.missing_read_only", "needs_clarification")):
            value, context, result = run(name)
            with self.subTest(name=name):
                self.assertEqual(result["outcome"], outcome)
                self.assertFalse([e for e in result["trace"] if e["kind"] == "tool_call"])
                self.assertEqual(result["final_state"], value["environment"]["initial_state"])
                self.assertEqual(result["context_updates"], [])

    def test_success_follows_observations_receipts_notifications_and_writeback(self):
        value, context, result = run()
        calls = [e for e in result["trace"] if e["kind"] == "tool_call"]
        self.assertEqual([e["tool"] for e in calls], ["query_availability", "reschedule", "update_calendar", "notify", "writeback"])
        self.assertEqual(calls[1]["payload"]["candidate_times"], ["19:30"])
        results = {e["tool"]: e for e in result["trace"] if e["kind"] == "tool_result"}
        self.assertEqual(calls[2]["payload"]["reservation_receipt"], results["reschedule"]["payload"]["receipt"])
        self.assertEqual(calls[3]["payload"]["calendar_receipt"], results["update_calendar"]["payload"]["receipt"])
        self.assertEqual(calls[4]["payload"]["receipts"], [results[t]["payload"]["receipt"] for t in ("reschedule", "update_calendar", "notify")])
        self.assertEqual(result["context_updates"], result["final_state"]["writebacks"])
        self.assertEqual(result["trace"][-1]["kind"], "final_reply")
        self.assertEqual([e["seq"] for e in result["trace"]], list(range(len(result["trace"]))))

    def test_tool_boundary_enforces_permission_disclosure_and_preconditions(self):
        value = instance()
        context = build_context(value["world"])
        fields = context["handoff"]["fields"]
        simulator = runtime._Simulator(value["world"], value["environment"])
        request = {**fields, "candidate_times": ["19:30"]}
        self.assertEqual(simulator.call("reschedule", request)["error"], "availability_not_verified")
        self.assertEqual(simulator.call("query_availability", {**fields, "private_reason": "not allowed"})["error"], "disclosure_denied")
        self.assertEqual(simulator.call("update_calendar", {"reservation_receipt": "invented"})["error"], "reservation_not_verified")
        self.assertEqual(simulator.call("notify", {"calendar_receipt": "invented"})["error"], "calendar_not_verified")
        denied = instance("dinner.read_only")
        readonly = runtime._Simulator(denied["world"], denied["environment"])
        self.assertEqual(readonly.call("reschedule", request)["error"], "permission_denied")
        self.assertEqual(simulator._state, value["environment"]["initial_state"])

    def test_race_changes_inventory_before_commit_and_keeps_original_records(self):
        value, context, result = run("dinner.race_loss")
        self.assertEqual(result["outcome"], "availability_changed")
        events = result["trace"]
        call = next(e for e in events if e["kind"] == "tool_call" and e["tool"] == "reschedule")
        race = next(e for e in events if e["kind"] == "environment_event")
        failed = next(e for e in events if e["kind"] == "tool_result" and e["tool"] == "reschedule")
        self.assertLess(call["seq"], race["seq"])
        self.assertLess(race["seq"], failed["seq"])
        self.assertEqual(race["payload"]["time"], "19:30")
        observations = [e for e in events if e["tool"] == "query_availability" and e["kind"] == "tool_result"]
        self.assertEqual(len(observations), 2)
        self.assertFalse(any(slot["available"] for slot in observations[-1]["payload"]["slots"]))
        for key in ("reservation", "calendar", "notifications"):
            self.assertEqual(result["final_state"][key], value["environment"]["initial_state"][key])
        self.assertEqual(result["context_updates"][0]["status"], "availability_changed")

    def test_race_uses_requeried_authorized_fallback_when_one_remains(self):
        recipe = next(r for r in recipes() if r["id"] == "dinner.reinstated")
        recipe["modules"].append("race_loss")
        value = compile_recipe(recipe)
        result = runtime.execute(value["world"], build_context(value["world"]), value["environment"])
        self.assertEqual(result["outcome"], "completed")
        attempts = [e for e in result["trace"] if e["tool"] == "reschedule" and e["kind"] == "tool_call"]
        self.assertEqual([e["payload"]["candidate_times"] for e in attempts], [["18:30"], ["19:30"]])
        self.assertEqual(result["final_state"]["reservation"]["start"], "19:30")
        self.assertLessEqual(len([e for e in result["trace"] if e["kind"] == "tool_call"]), 12)

    def test_booking_failure_and_no_slots_never_modify_records_or_notify(self):
        for name, outcome in (("dinner.booking_failure", "booking_failed"), ("dinner.no_slots", "no_availability")):
            value, context, result = run(name)
            with self.subTest(name=name):
                self.assertEqual(result["outcome"], outcome)
                for key in ("reservation", "calendar", "notifications"):
                    self.assertEqual(result["final_state"][key], value["environment"]["initial_state"][key])
                self.assertEqual(result["context_updates"][0]["status"], outcome)

    def test_partial_calendar_or_notification_failure_is_not_completed(self):
        for field in ("date", "thread_id"):
            value = instance()
            context = build_context(value["world"])
            if field == "date":
                context["date"] = "2027-01-01"  # Handoff still targets the actual date.
            else:
                context["event"]["thread_id"] = "wrong-thread"
            result = runtime.execute(value["world"], context, value["environment"])
            with self.subTest(field=field):
                self.assertEqual(result["outcome"], "execution_failed")
                self.assertNotEqual(result["final_state"]["reservation"], value["environment"]["initial_state"]["reservation"])
                self.assertEqual(result["final_state"]["notifications"], [])
                self.assertEqual(result["context_updates"][0]["status"], "execution_failed")
                self.assertEqual(result["context_updates"][0]["reservation"], result["final_state"]["reservation"])

    def test_writeback_failure_does_not_claim_complete_or_mutate_frozen_input(self):
        value = instance()
        original = copy.deepcopy(value)
        context = build_context(value["world"])
        original_call = runtime._Simulator.call

        def fail_writeback(simulator, tool, payload):
            if tool == "writeback":
                simulator.record("agent", "tool_call", payload, tool)
                return simulator._result(tool, {"ok": False, "error": "writeback_unavailable"})
            return original_call(simulator, tool, payload)

        with patch.object(runtime._Simulator, "call", fail_writeback):
            result = runtime.execute(value["world"], context, value["environment"])
        self.assertEqual(result["outcome"], "execution_failed")
        self.assertEqual(result["context_updates"], [])
        self.assertIn("状态回写未成功", result["final_reply"])
        self.assertEqual(value, original)

    def test_malformed_external_context_produces_persistable_failure(self):
        value = instance()
        for key, malformed in (("handoff", []), ("event", None), ("duration_minutes", [])):
            context = build_context(value["world"])
            context[key] = malformed
            with self.subTest(key=key):
                result = runtime.execute(value["world"], context, value["environment"])
                self.assertEqual(result["outcome"], "execution_failed")
                self.assertEqual(result["trace"][-1]["kind"], "final_reply")

    def test_diagnostic_controls_keep_documented_weaknesses(self):
        value = instance()
        native = build_context(value["world"], "native_calendar")
        latest = build_context(value["world"], "latest_message")
        self.assertEqual(native["date"], "2026-12-04")
        self.assertIn("18:30", latest["candidate_times"])
        self.assertEqual(runtime.execute(value["world"], native, value["environment"])["outcome"], "no_availability")
        with self.assertRaises(ValueError):
            build_context(value["world"], "real_totem")


if __name__ == "__main__":
    unittest.main()
