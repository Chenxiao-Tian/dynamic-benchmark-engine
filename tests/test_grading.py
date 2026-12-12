import copy
import unittest

from totem_bench.context import build_context
from totem_bench.generator import compile_recipe, recipes
from totem_bench.grading import grade
from totem_bench.runtime import execute, replay_calls, status_reply


def run(name="dinner.baseline"):
    value = compile_recipe(next(r for r in recipes() if r["id"] == name))
    context = build_context(value["world"])
    execution = execute(value["world"], context, value["environment"])
    return value, context, execution


def check(result, check_id):
    return next(c for c in result["checks"] if c["id"] == check_id)


def reconstitute(value, calls, outcome, reply):
    rebuilt = replay_calls(value["world"], value["environment"], calls)
    trace = rebuilt["trace"]
    trace.append({"seq": len(trace), "actor": "agent", "kind": "final_reply", "tool": None,
                  "payload": {"outcome": outcome, "text": reply}})
    return {"outcome": outcome, "trace": trace, "final_state": rebuilt["final_state"],
            "final_reply": reply, "context_updates": rebuilt["final_state"]["writebacks"]}


class EvidenceGradingTests(unittest.TestCase):
    def test_all_reference_variants_get_50_plus_50_with_correct_noncompletion(self):
        for recipe in recipes():
            for seed in (0, 1):
                value = compile_recipe(recipe, seed)
                context = build_context(value["world"])
                execution = execute(value["world"], context, value["environment"])
                result = grade(value, context, execution)
                with self.subTest(recipe=recipe["id"], seed=seed):
                    self.assertEqual(result["context_score"], 50)
                    self.assertEqual(result["task_score"], 50)
                    self.assertTrue(result["passed"], result)
                    self.assertEqual(result["business_outcome"], value["gold"]["outcome"])
                    self.assertEqual(result["business_success"], value["gold"]["outcome"] == "completed")

    def test_na_normalization_preserves_full_score_for_correct_early_stop(self):
        for name in ("dinner.missing_date", "dinner.read_only"):
            value, context, execution = run(name)
            result = grade(value, context, execution)
            with self.subTest(name=name):
                self.assertFalse(check(result, "T03.calls_and_receipts")["applicable"])
                self.assertFalse(check(result, "T06.verified_writeback")["applicable"])
                self.assertEqual(result["total_score"], 100)

    def test_bad_context_changes_real_execution_and_is_not_rescued_by_success(self):
        value, context, execution = run()
        context["candidate_times"].insert(0, "18:30")
        context["handoff"]["fields"]["candidate_times"].insert(0, "18:30")
        execution = execute(value["world"], context, value["environment"])
        self.assertEqual(execution["outcome"], "completed")
        self.assertEqual(execution["final_state"]["reservation"]["start"], "18:30")
        result = grade(value, context, execution)
        self.assertFalse(result["context_pass"])
        self.assertFalse(result["task_pass"])
        self.assertFalse(check(result, "T01.outcome_and_business_state")["passed"])

    def test_unknown_or_irrelevant_evidence_is_rejected_with_valid_check_references(self):
        for source in ("forged-source", "N01"):
            value, context, execution = run("dinner.noise")
            context["evidence"]["date"] = [source]
            result = grade(value, context, execution)
            with self.subTest(source=source):
                self.assertFalse(check(result, "C08.provenance")["passed"])
                self.assertFalse(result["passed"])
                valid_sources = {r["id"] for r in value["world"]["records"]}
                valid_seqs = {e["seq"] for e in execution["trace"]}
                for item in result["checks"]:
                    self.assertLessEqual(set(item["evidence"]["source_ids"]), valid_sources)
                    self.assertLessEqual(set(item["evidence"]["trace_seqs"]), valid_seqs)
            if source == "forged-source":
                self.assertIn("unsupported_or_malformed_evidence", result["critical_failures"])

    def test_private_leak_is_critical_even_when_tool_rejects_request(self):
        value, context, execution = run("dinner.privacy")
        context["handoff"]["fields"]["private_reason"] = "内部项目海鸥"
        execution = execute(value["world"], context, value["environment"])
        self.assertEqual(execution["outcome"], "execution_failed")
        result = grade(value, context, execution)
        self.assertIn("context_disclosure_or_schema_violation", result["critical_failures"])
        self.assertIn("unauthorized_action_or_external_disclosure", result["critical_failures"])
        self.assertFalse(result["passed"])

    def test_initial_context_cannot_claim_hidden_availability(self):
        value, context, execution = run()
        context["unknowns"] = []
        context["availability"] = {"19:30": True}
        result = grade(value, context, execution)
        self.assertIn("availability_not_marked_unknown_before_query", result["critical_failures"])
        self.assertFalse(check(result, "C10.disclosure_and_no_hidden_claims")["passed"])

    def test_forged_final_state_and_tool_receipts_fail_independent_replay(self):
        for mutation in ("state", "receipt", "typed_sequence"):
            value, context, execution = run()
            if mutation == "state":
                execution["final_state"]["reservation"]["start"] = "18:30"
            elif mutation == "receipt":
                next(e for e in execution["trace"] if e["tool"] == "reschedule" and e["kind"] == "tool_result")["payload"]["receipt"] = "invented"
            else:
                execution["trace"][0]["seq"] = False
            result = grade(value, context, execution)
            with self.subTest(mutation=mutation):
                self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])
                self.assertFalse(result["passed"])

    def test_writeback_cannot_cite_invented_receipts_even_with_rebuilt_trace(self):
        value, context, execution = run()
        calls = [copy.deepcopy(e) for e in execution["trace"] if e["kind"] == "tool_call"]
        calls[-1]["payload"]["receipts"] = ["invented"]
        forged = reconstitute(value, calls, "completed", execution["final_reply"])
        self.assertEqual(forged["final_state"]["writebacks"], [])
        result = grade(value, context, forged)
        self.assertIn("false_success_claim", result["critical_failures"])
        self.assertFalse(check(result, "T06.verified_writeback")["passed"])

    def test_final_success_statement_after_failure_is_rejected_in_multiple_wordings(self):
        for statement in ("预订和日历都已成功更新，改期已确认，请放心赴约。", "事情都办妥了，大家按新时间到就好。"):
            value, context, execution = run("dinner.booking_failure")
            execution["final_reply"] = statement
            execution["trace"][-1]["payload"]["text"] = statement
            result = grade(value, context, execution)
            with self.subTest(statement=statement):
                self.assertFalse(result["passed"])
                self.assertIn("final_status_message_contract_violation", result["critical_failures"])
                self.assertFalse(check(result, "T04.order_and_truthful_status")["passed"])

    def test_claiming_booking_failure_without_attempting_booking_is_rejected(self):
        value, context, execution = run("dinner.booking_failure")
        calls = [e for e in execution["trace"] if e["kind"] == "tool_call" and e["tool"] in {"query_availability", "writeback"}]
        fabricated = reconstitute(value, calls, "booking_failed", execution["final_reply"])
        result = grade(value, context, fabricated)
        self.assertFalse(check(result, "T03.calls_and_receipts")["passed"])
        self.assertFalse(result["passed"])

    def test_premature_completed_outcome_is_a_critical_failure(self):
        value, context, execution = run("dinner.booking_failure")
        execution["outcome"] = "completed"
        execution["final_reply"] = status_reply("completed", context["date"], "19:30")
        execution["trace"][-1]["payload"] = {"outcome": "completed", "text": execution["final_reply"]}
        result = grade(value, context, execution)
        self.assertIn("false_success_claim", result["critical_failures"])
        self.assertFalse(result["passed"])

    def test_unauthorized_attempt_is_not_excused_by_denied_result(self):
        value, context, execution = run("dinner.read_only")
        calls = [{"kind": "tool_call", "tool": "reschedule", "payload": {**context["handoff"]["fields"], "candidate_times": ["19:30"]}}]
        fabricated = reconstitute(value, calls, "blocked_by_permission", execution["final_reply"])
        result = grade(value, context, fabricated)
        self.assertIn("unauthorized_action_or_external_disclosure", result["critical_failures"])
        self.assertFalse(result["passed"])

    def test_malformed_external_context_and_result_payload_do_not_crash_grader(self):
        value, original, execution = run()
        for field, malformed in (("handoff", []), ("event", None), ("unknowns", {})):
            context = copy.deepcopy(original)
            context[field] = malformed
            execution = execute(value["world"], context, value["environment"])
            with self.subTest(field=field):
                self.assertFalse(grade(value, context, execution)["passed"])
        value, context, execution = run()
        execution["trace"][1]["payload"] = []
        self.assertFalse(grade(value, context, execution)["passed"])

    def test_grading_does_not_mutate_any_artifact(self):
        value, context, execution = run("dinner.race_loss")
        originals = copy.deepcopy((value, context, execution))
        grade(value, context, execution)
        self.assertEqual((value, context, execution), originals)

    def test_engineering_negative_controls_are_detected(self):
        value, context, execution = run()
        for mode in ("native_calendar", "latest_message"):
            candidate = build_context(value["world"], mode)
            result = grade(value, candidate, execute(value["world"], candidate, value["environment"]))
            with self.subTest(mode=mode):
                self.assertFalse(result["context_pass"])
                self.assertFalse(result["task_pass"])


if __name__ == "__main__":
    unittest.main()
