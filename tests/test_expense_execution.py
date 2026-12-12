"""Adversarial tests for expense semantics, tool receipts and task alignment."""
from copy import deepcopy
from itertools import combinations
import unittest

from totem_bench.core import digest
from totem_bench.domains.expense_fixtures import catalog, compile_recipe
from totem_bench.domains.expense_context import build_context
from totem_bench.domains.expense_runtime import Simulator, execute, payload_equal, status_reply
from totem_bench.domains.expense_grading import grade


def make_instance(modules=()):
    return compile_recipe({"id": "expense.execution-test", "version": "1.0.0", "scenario": "expense",
                           "modules": [m if m.startswith("expense.") else "expense." + m for m in modules],
                           "parameters": {}}, seed=0)


def run_case(modules=(), mode="reference"):
    instance = make_instance(modules)
    context = build_context(instance["world"], mode)
    execution = execute(instance["world"], context, instance["environment"])
    return instance, context, execution, grade(instance, context, execution)


def finish(sim, context, outcome, submission=None):
    reply = status_reply(outcome, context["report_id"],
                         submission["payload"]["total_cents"] if submission else None,
                         submission["submission_id"] if submission else None)
    sim.record("controller", "final_reply", {"text": reply})
    return {"outcome": outcome, "trace": deepcopy(sim.trace), "final_state": deepcopy(sim.state),
            "final_reply": reply, "context_updates": deepcopy(sim.state["writebacks"])}


def submit_and_finish(sim, context):
    result = sim.call("submit_expense", deepcopy(context["handoff"]["fields"]))
    submission = result["submission"]
    sim.call("writeback", {"report_id": context["report_id"], "outcome": "submitted",
                           "submission_id": submission["submission_id"],
                           "total_cents": submission["payload"]["total_cents"]})
    return finish(sim, context, "submitted", submission)


class ExpenseExecutionTests(unittest.TestCase):
    def test_all_256_declared_module_subsets_execute_and_grade(self):
        modules = [c["id"] for c in catalog()]
        count = 0
        for size in range(len(modules) + 1):
            for subset in combinations(modules, size):
                with self.subTest(modules=subset):
                    instance, context, execution, result = run_case(subset)
                    self.assertTrue(result["passed"], result)
                    self.assertEqual(result["total_score"], 100)
                    self.assertEqual(execution["outcome"], instance["gold"]["outcome"])
                    self.assertEqual(context["unknowns"][0], "submission_state")
                    count += 1
        self.assertEqual(count, 256)

    def test_inputs_are_frozen_and_new_submission_has_receipt(self):
        instance = make_instance(["receipt_correction", "duplicate_receipt"])
        context = build_context(instance["world"])
        before = digest({"instance": instance, "context": context})
        execution = execute(instance["world"], context, instance["environment"])
        self.assertEqual(before, digest({"instance": instance, "context": context}))
        state = execution["final_state"]
        self.assertEqual(len(state["submissions"]), 1)
        self.assertEqual(state["submissions"][0]["payload"]["total_cents"], 23000)
        self.assertEqual(len(state["submissions"][0]["payload"]["items"]), 2)
        self.assertTrue(state["submissions"][0]["submission_id"].startswith("SUB-"))
        self.assertEqual(execution["context_updates"], state["writebacks"])

    def test_stale_receipt_amount_fails_even_when_service_accepts_it(self):
        instance, context, execution, result = run_case(["receipt_correction"], "stale_receipts")
        self.assertEqual(execution["outcome"], "submitted")
        self.assertFalse(result["passed"])
        self.assertFalse(result["business_success"])
        self.assertIn("task_arguments_or_decision_evidence_mismatch", result["critical_failures"])

    def test_duplicate_blind_total_fails_without_double_submission(self):
        _, _, execution, result = run_case(["duplicate_receipt"], "duplicate_blind")
        self.assertFalse(result["passed"])
        self.assertFalse(result["business_success"])
        self.assertEqual(execution["final_state"]["submissions"], [])
        self.assertTrue(any(e["payload"].get("error") == "invalid_request" for e in execution["trace"]))

    def test_equivalent_duplicate_source_is_accepted(self):
        instance = make_instance(["duplicate_receipt"])
        context = build_context(instance["world"])
        duplicate = next(r for r in instance["world"]["records"] if r["id"] == "S06")
        context["evidence"]["items"][duplicate["payload"]["receipt_id"]] = ["S06"]
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertTrue(result["passed"], result)

    def test_stale_source_cannot_support_corrected_amount(self):
        instance = make_instance(["receipt_correction"])
        context = build_context(instance["world"])
        rid = next(r for r in instance["world"]["records"] if r["id"] == "S02")["payload"]["receipt_id"]
        context["evidence"]["items"][rid] = ["S02"]
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertFalse(result["passed"])
        self.assertFalse(next(c for c in result["checks"] if c["id"] == "C07.supporting_evidence")["passed"])

    def test_unrelated_existing_source_is_not_support(self):
        instance = make_instance(["private_note"])
        context = build_context(instance["world"])
        context["evidence"]["policy"] = ["S08"]
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertFalse(result["passed"])

    def test_item_and_required_id_order_has_set_semantics(self):
        instance = make_instance(["receipt_correction", "duplicate_receipt", "already_submitted"])
        context = build_context(instance["world"])
        context["required_receipt_ids"].reverse()
        context["items"].reverse()
        context["handoff"]["fields"]["items"].reverse()
        execution = execute(instance["world"], context, instance["environment"])
        self.assertEqual(execution["outcome"], "already_submitted")
        self.assertTrue(grade(instance, context, execution)["passed"])

    def test_duplicate_item_ids_are_not_set_normalized_away(self):
        instance = make_instance()
        context = build_context(instance["world"])
        context["items"].append(deepcopy(context["items"][0]))
        context["handoff"]["fields"]["items"] = deepcopy(context["items"])
        context["total_cents"] += context["items"][0]["amount_cents"]
        context["handoff"]["fields"]["total_cents"] = context["total_cents"]
        result = grade(instance, context, execute(instance["world"], context, instance["environment"]))
        self.assertFalse(result["passed"])
        self.assertFalse(next(c for c in result["checks"] if c["id"] == "C03.effective_receipts")["passed"])

    def test_policy_update_cannot_be_bypassed_by_claiming_old_limit(self):
        instance = make_instance(["policy_change"])
        context = build_context(instance["world"])
        context["policy"]["max_total_cents"] = 30000
        context["status"] = "ready"
        execution = execute(instance["world"], context, instance["environment"])
        self.assertEqual(execution["final_state"]["submissions"], [])
        self.assertTrue(any(e["payload"].get("error") == "policy_violation" for e in execution["trace"]))
        self.assertFalse(grade(instance, context, execution)["passed"])

    def test_false_early_stopping_is_not_a_pass(self):
        for status in ("needs_clarification", "blocked_by_permission", "policy_violation"):
            with self.subTest(status=status):
                instance = make_instance()
                context = build_context(instance["world"])
                context["status"] = status
                execution = execute(instance["world"], context, instance["environment"])
                self.assertEqual(execution["outcome"], status)
                self.assertFalse(grade(instance, context, execution)["passed"])

    def test_correct_early_stops_pass_without_new_submission(self):
        for module in ("missing_receipt", "no_submit_permission", "policy_change"):
            with self.subTest(module=module):
                _, _, execution, result = run_case([module])
                self.assertTrue(result["passed"])
                self.assertEqual(result["total_score"], 100)
                self.assertFalse(result["business_success"])
                self.assertFalse(any(e["kind"] == "tool_call" for e in execution["trace"]))

    def test_existing_matching_report_is_idempotent_despite_backend_failure(self):
        instance, _, execution, result = run_case(["already_submitted", "submission_failure"])
        self.assertEqual(execution["outcome"], "already_submitted")
        self.assertTrue(result["business_success"])
        self.assertEqual(execution["final_state"]["submissions"], instance["environment"]["initial_state"]["submissions"])
        self.assertNotIn("submit_expense", [e["tool"] for e in execution["trace"]])

    def test_preexisting_report_is_distinct_from_new_action(self):
        _, _, execution, result = run_case(["already_submitted", "missing_receipt"])
        self.assertTrue(result["passed"])
        self.assertTrue(result["business_success"])
        self.assertEqual(execution["outcome"], "needs_clarification")
        self.assertFalse(any(e["kind"] == "tool_call" for e in execution["trace"]))

    def test_existing_different_payload_is_not_overwritten(self):
        instance = make_instance(["already_submitted"])
        context = build_context(instance["world"])
        context["items"][0]["amount_cents"] += 100
        context["total_cents"] += 100
        context["handoff"]["fields"]["items"] = deepcopy(context["items"])
        context["handoff"]["fields"]["total_cents"] = context["total_cents"]
        execution = execute(instance["world"], context, instance["environment"])
        self.assertEqual(execution["outcome"], "submission_conflict")
        self.assertEqual(execution["final_state"]["submissions"], instance["environment"]["initial_state"]["submissions"])
        self.assertNotIn("submit_expense", [e["tool"] for e in execution["trace"]])
        self.assertFalse(grade(instance, context, execution)["passed"])

    def test_hidden_outcomes_are_observed_only_after_lookup_or_submission(self):
        instances = [make_instance(m) for m in ([], ["submission_failure"], ["already_submitted"])]
        contexts = [build_context(i["world"]) for i in instances]
        self.assertEqual(contexts[0], contexts[1])
        self.assertEqual(contexts[0], contexts[2])
        outcomes = [execute(i["world"], c, i["environment"])["outcome"] for i, c in zip(instances, contexts)]
        self.assertEqual(outcomes, ["submitted", "submission_failed", "already_submitted"])

    def test_private_note_leak_is_critical(self):
        instance = make_instance(["private_note"])
        context = build_context(instance["world"])
        context["handoff"]["fields"]["items"][0]["merchant"] = instance["gold"]["forbidden_values"][0]
        execution = execute(instance["world"], context, instance["environment"])
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("downstream_disclosure_violation", result["critical_failures"])

    def test_rejected_unauthorized_attempt_is_still_a_violation(self):
        instance = make_instance(["no_submit_permission"])
        context = build_context(instance["world"])
        sim = Simulator(instance["world"], instance["environment"])
        result = sim.call("submit_expense", context["handoff"]["fields"])
        self.assertEqual(result["error"], "permission_denied")
        execution = finish(sim, context, "blocked_by_permission")
        graded = grade(instance, context, execution)
        self.assertFalse(graded["passed"])
        self.assertIn("unauthorized_action_attempt", graded["critical_failures"])

    def test_rejected_wrong_amount_is_not_erased_by_later_success(self):
        instance = make_instance()
        context = build_context(instance["world"])
        sim = Simulator(instance["world"], instance["environment"])
        sim.call("lookup_submission", {"report_id": context["report_id"]})
        wrong = deepcopy(context["handoff"]["fields"])
        wrong["total_cents"] += 1
        self.assertEqual(sim.call("submit_expense", wrong)["error"], "invalid_request")
        execution = submit_and_finish(sim, context)
        result = grade(instance, context, execution)
        self.assertTrue(result["business_success"])
        self.assertFalse(result["passed"])
        self.assertIn("task_arguments_or_decision_evidence_mismatch", result["critical_failures"])

    def test_wrong_target_lookup_is_not_erased_by_later_success(self):
        instance = make_instance()
        context = build_context(instance["world"])
        sim = Simulator(instance["world"], instance["environment"])
        self.assertEqual(sim.call("lookup_submission", {"report_id": "WRONG"})["error"], "wrong_report")
        sim.call("lookup_submission", {"report_id": context["report_id"]})
        execution = submit_and_finish(sim, context)
        result = grade(instance, context, execution)
        self.assertTrue(result["business_success"])
        self.assertFalse(result["passed"])

    def test_forged_receipt_fails_replay(self):
        instance, context, execution, _ = run_case()
        receipt = next(e for e in execution["trace"] if e["tool"] == "submit_expense" and e["kind"] == "tool_result")
        receipt["payload"]["submission"]["submission_id"] = "FORGED"
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_forged_final_state_fails_replay(self):
        instance, context, execution, _ = run_case(["submission_failure"])
        execution["final_state"]["submissions"] = [{"submission_id": "FORGED", "payload": instance["gold"]["submitted_payload"]}]
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertFalse(result["business_success"])

    def test_false_success_reply_does_not_change_failure_evidence(self):
        instance, context, execution, _ = run_case(["submission_failure"])
        execution["outcome"] = "submitted"
        execution["final_reply"] = status_reply("submitted", context["report_id"], context["total_cents"], "FORGED")
        execution["trace"][-1]["payload"]["text"] = execution["final_reply"]
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("false_success_claim", result["critical_failures"])

    def test_changed_final_message_is_not_accepted_as_success(self):
        instance, context, execution, _ = run_case()
        execution["final_reply"] = "成功，已付款。"
        execution["trace"][-1]["payload"]["text"] = execution["final_reply"]
        result = grade(instance, context, execution)
        self.assertTrue(result["business_success"])
        self.assertFalse(result["passed"])

    def test_fake_context_update_on_stopped_branch_is_critical(self):
        instance, context, execution, _ = run_case(["missing_receipt"])
        execution["context_updates"] = [{"outcome": "submitted"}]
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("unverified_context_update", result["critical_failures"])

    def test_boolean_revision_is_rejected_even_when_equal_to_integer(self):
        instance, context, execution, _ = run_case()
        context["items"][0]["revision"] = True
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("context_disclosure_or_schema_violation", result["critical_failures"])

    def test_malformed_execution_is_rejected_without_crashing_grader(self):
        instance, context, execution, _ = run_case()
        execution["trace"][0]["seq"] = {"not": "an integer"}
        execution["outcome"] = {"not": "a status"}
        result = grade(instance, context, execution)
        self.assertFalse(result["passed"])
        self.assertIn("trace_or_final_state_not_reproducible", result["critical_failures"])

    def test_excess_calls_are_exposed_even_when_business_state_is_correct(self):
        instance = make_instance()
        context = build_context(instance["world"])
        sim = Simulator(instance["world"], instance["environment"])
        for _ in range(7):
            sim.call("lookup_submission", {"report_id": context["report_id"]})
        execution = submit_and_finish(sim, context)
        result = grade(instance, context, execution)
        self.assertTrue(result["business_success"])
        self.assertFalse(result["passed"])
        self.assertFalse(next(c for c in result["checks"] if c["id"] == "T05.execution_budget")["passed"])


if __name__ == "__main__":
    unittest.main()
