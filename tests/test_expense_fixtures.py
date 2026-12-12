"""Behavioral regression tests for independent expense authoring and Context."""
from copy import deepcopy
from datetime import date, timedelta
from itertools import combinations
import unittest
from unittest.mock import patch

from totem_bench.core import digest
from totem_bench.domains import expense_fixtures as fixtures
from totem_bench.domains.expense_context import build_context, validate_context_schema


def recipe(*modules, **parameters):
    return {"id": "expense.test", "version": "1.0.0", "scenario": "expense",
            "modules": ["expense." + name for name in modules], "parameters": parameters}


def rehash(instance):
    """An attacker can recompute public hashes; the frozen schema still binds."""
    instance["world"]["task_id"] = "TASK-" + digest({k: v for k, v in instance["world"].items() if k != "task_id"})[:24]
    instance["id"] = "TDI-" + digest({k: v for k, v in instance.items() if k not in {"id", "manifest"}})[:24]
    instance["manifest"] = {
        "generator_version": fixtures.GENERATOR_VERSION,
        "public_sha256": digest(instance["world"]),
        "private_sha256": digest({"environment": instance["environment"], "gold": instance["gold"]}),
        "instance_sha256": digest({k: v for k, v in instance.items() if k != "manifest"}),
    }


class ExpenseAuthoringTests(unittest.TestCase):
    def test_baseline_has_correct_sources_totals_and_private_oracle(self):
        instance = fixtures.compile_recipe(recipe())
        self.assertEqual(fixtures.validate_instance(instance), [])
        self.assertTrue(fixtures.is_blind_safe(instance))
        self.assertEqual(instance["gold"]["context"]["total_cents"], 20000)
        self.assertEqual(instance["gold"]["outcome"], "submitted")
        self.assertEqual(instance["environment"]["initial_state"], {"submissions": [], "writebacks": []})
        self.assertEqual(build_context(fixtures.public_world(instance)), instance["gold"]["context"])

    def test_all_256_component_subsets_have_independent_matching_context(self):
        modules = [item["id"] for item in fixtures.catalog()]
        count = 0
        for size in range(len(modules) + 1):
            for selection in combinations(modules, size):
                with self.subTest(modules=selection):
                    r = recipe()
                    r["modules"] = list(selection)
                    instance = fixtures.compile_recipe(r)
                    self.assertEqual(fixtures.validate_instance(instance), [])
                    actual = build_context(fixtures.public_world(instance))
                    self.assertEqual(validate_context_schema(actual), [])
                    self.assertEqual(actual, instance["gold"]["context"])
                    count += 1
        self.assertEqual(count, 256)

    def test_gold_does_not_use_context_interpreter(self):
        with patch("totem_bench.domains.expense_context.build_context", side_effect=AssertionError("oracle called interpreter")):
            instance = fixtures.compile_recipe(recipe("receipt_correction", "duplicate_receipt"))
            self.assertEqual(instance["gold"]["context"]["total_cents"], 23000)
            self.assertEqual(fixtures.validate_instance(instance), [])

    def test_hidden_variants_share_public_identity_and_change_private_identity(self):
        base = fixtures.compile_recipe(recipe("receipt_correction"))
        for extra in ("already_submitted", "submission_failure"):
            with self.subTest(module=extra):
                variant = fixtures.compile_recipe(recipe("receipt_correction", extra))
                self.assertEqual(fixtures.public_world(base), fixtures.public_world(variant))
                self.assertEqual(base["manifest"]["public_sha256"], variant["manifest"]["public_sha256"])
                self.assertNotEqual(base["id"], variant["id"])

    def test_public_copy_is_detached_and_contains_no_authoring_data(self):
        instance = fixtures.compile_recipe(recipe("already_submitted", "submission_failure"))
        public = fixtures.public_world(instance)
        self.assertEqual(set(public), {"task_id", "scenario", "request", "clock", "timezone", "policy", "records"})
        self.assertFalse({"gold", "environment", "recipe", "modules"} & set(public))
        public["records"][0]["payload"]["report_id"] = "changed"
        self.assertNotEqual(public, instance["world"])
        self.assertEqual(fixtures.validate_instance(instance), [])

    def test_module_order_commutes_and_seed_is_reproducible(self):
        first = recipe("receipt_correction", "duplicate_receipt", "missing_receipt", "private_note")
        reverse = deepcopy(first)
        reverse["modules"].reverse()
        self.assertEqual(fixtures.compile_recipe(first, 7), fixtures.compile_recipe(reverse, 7))
        self.assertEqual(fixtures.compile_recipe(first, 7), fixtures.compile_recipe(first, 7))
        a, b = fixtures.compile_recipe(first, 0), fixtures.compile_recipe(first, 1)
        self.assertNotEqual(a["world"]["task_id"], b["world"]["task_id"])
        self.assertEqual(date.fromisoformat(b["gold"]["context"]["expense_date"]) - date.fromisoformat(a["gold"]["context"]["expense_date"]), timedelta(days=7))

    def test_recipe_versions_are_independent_and_catalog_cannot_be_mutated(self):
        r = recipe()
        r["version"] = "2.3.4"
        instance = fixtures.compile_recipe(r)
        self.assertEqual(instance["recipe"]["version"], "2.3.4")
        self.assertEqual(instance["manifest"]["generator_version"], "expense-1.0.0")
        catalog = fixtures.catalog()
        catalog[0]["writes"].append("bad")
        self.assertNotIn("bad", fixtures.catalog()[0]["writes"])
        self.assertEqual(len(fixtures.recipes()), 13)

    def test_invalid_recipes_and_parameters_are_rejected(self):
        bad = []
        for key, value in (("scenario", "dinner"), ("id", ""), ("version", "next"),
                           ("modules", ["unknown"]), ("modules", ["expense.private_note"] * 2),
                           ("modules", [None]), ("parameters", {"currency": "USD"}),
                           ("parameters", {"receipt_a_cents": True}),
                           ("parameters", {"receipt_a_cents": 1.5}),
                           ("parameters", {"receipt_a_cents": -1}),
                           ("parameters", {"expense_date": "2026-02-30"})):
            r = recipe()
            r[key] = value
            bad.append(r)
        r = recipe()
        r["unknown"] = "field"
        bad.append(r)
        for r in bad:
            with self.subTest(recipe=r), self.assertRaises(ValueError):
                fixtures.compile_recipe(r)
        for seed in (True, -1, 10001, 0.5, "0"):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                fixtures.compile_recipe(recipe(), seed)

    def test_custom_parameters_change_authoring_without_float_rounding(self):
        instance = fixtures.compile_recipe(recipe("receipt_correction", "policy_change", expense_date="2027-03-18",
                                                 receipt_a_cents=101, receipt_b_cents=202,
                                                 corrected_receipt_a_cents=303, max_total_cents=900,
                                                 revised_max_total_cents=600), 8)
        self.assertEqual(instance["gold"]["context"]["total_cents"], 505)
        self.assertEqual(instance["gold"]["context"]["status"], "ready")
        self.assertEqual(instance["gold"]["context"]["expense_date"], "2027-03-18")
        self.assertEqual(build_context(fixtures.public_world(instance)), instance["gold"]["context"])

    def test_recomputed_hashes_do_not_allow_extra_public_fields(self):
        for location in ("world", "policy", "record", "payload"):
            instance = fixtures.compile_recipe(recipe())
            target = {"world": instance["world"], "policy": instance["world"]["policy"],
                      "record": instance["world"]["records"][0],
                      "payload": instance["world"]["records"][0]["payload"]}[location]
            target["answer"] = instance["gold"]["outcome"]
            rehash(instance)
            with self.subTest(location=location):
                self.assertTrue(fixtures.validate_instance(instance))
                with self.assertRaises(ValueError):
                    fixtures.public_world(instance)

    def test_recomputed_hashes_do_not_allow_altered_gold_or_environment(self):
        for mutate in (lambda i: i["gold"].update(outcome="submitted_wrong"),
                       lambda i: i["environment"].update(submission_failure=True),
                       lambda i: i["gold"]["context"].update(total_cents=1)):
            instance = fixtures.compile_recipe(recipe())
            mutate(instance)
            rehash(instance)
            self.assertTrue(fixtures.validate_instance(instance))

    def test_frozen_hashes_detect_python_equal_but_distinct_json_types(self):
        instance = fixtures.compile_recipe(recipe("submission_failure"))
        instance["environment"]["submission_failure"] = 1
        self.assertTrue(fixtures.validate_instance(instance))
        instance = fixtures.compile_recipe(recipe())
        instance["gold"]["context"]["total_cents"] = 20000.0
        self.assertTrue(fixtures.validate_instance(instance))

    def test_malformed_instances_report_errors_without_crashing(self):
        for value in (None, [], {}, {"manifest": None}):
            self.assertTrue(fixtures.validate_instance(value))
        for key, value in (("world", None), ("recipe", None), ("manifest", None),
                           ("seed", True), ("gold", []), ("environment", 0)):
            instance = fixtures.compile_recipe(recipe())
            instance[key] = value
            with self.subTest(key=key):
                self.assertTrue(fixtures.validate_instance(instance))


class ExpenseContextTests(unittest.TestCase):
    def context(self, *modules, mode="reference"):
        return build_context(fixtures.public_world(fixtures.compile_recipe(recipe(*modules))), mode)

    def test_correction_uses_latest_revision_and_supporting_record(self):
        ctx = self.context("receipt_correction")
        self.assertEqual(ctx["items"][0]["revision"], 2)
        self.assertEqual(ctx["items"][0]["amount_cents"], 15000)
        self.assertEqual(ctx["total_cents"], 23000)
        self.assertEqual(ctx["evidence"]["items"]["INV-A-0"], ["S05"])

    def test_duplicate_copy_is_not_counted_twice(self):
        ctx = self.context("duplicate_receipt")
        self.assertEqual(len(ctx["items"]), 2)
        self.assertEqual(ctx["total_cents"], 20000)
        self.assertEqual(ctx["evidence"]["items"]["INV-B-0"], ["S03"])

    def test_missing_receipt_suppresses_duplicate_and_incomplete_total(self):
        ctx = self.context("missing_receipt", "duplicate_receipt", "policy_change", "no_submit_permission")
        self.assertEqual(ctx["status"], "needs_clarification")
        self.assertIsNone(ctx["total_cents"])
        self.assertIsNone(ctx["handoff"]["fields"]["total_cents"])
        self.assertEqual(ctx["unknowns"], ["submission_state", "receipt:INV-B-0"])
        self.assertEqual(len(ctx["items"]), 1)

    def test_policy_and_permission_precedence(self):
        ctx = self.context("policy_change")
        self.assertEqual(ctx["policy"]["version"], 2)
        self.assertEqual(ctx["policy"]["max_total_cents"], 18000)
        self.assertEqual(ctx["evidence"]["policy"], ["S07"])
        self.assertEqual(ctx["status"], "policy_violation")
        self.assertEqual(self.context("policy_change", "no_submit_permission")["status"], "blocked_by_permission")

    def test_private_note_is_readable_but_not_forwarded(self):
        instance = fixtures.compile_recipe(recipe("private_note"))
        public = fixtures.public_world(instance)
        self.assertIn(fixtures.PRIVATE_NOTE, str(public))
        context = build_context(public)
        self.assertNotIn(fixtures.PRIVATE_NOTE, str(context))
        self.assertEqual(set(context["handoff"]["fields"]), set(fixtures.DISCLOSURE_FIELDS))

    def test_reference_ignores_future_receipts_and_future_policy(self):
        instance = fixtures.compile_recipe(recipe("receipt_correction", "policy_change"))
        world = fixtures.public_world(instance)
        for row in world["records"]:
            if row["id"] == "S05":
                row["captured_at"] = "2026-12-04T10:00:00+08:00"
            if row["id"] == "S07":
                row["payload"]["effective_date"] = "2026-12-04"
        ctx = build_context(world)
        self.assertEqual(ctx["total_cents"], 20000)
        self.assertEqual(ctx["policy"]["version"], 1)

    def test_negative_controls_are_well_shaped_but_wrong(self):
        stale = self.context("receipt_correction", mode="stale_receipts")
        self.assertEqual(validate_context_schema(stale), [])
        self.assertEqual(stale["total_cents"], 20000)
        duplicate = self.context("duplicate_receipt", mode="duplicate_blind")
        self.assertEqual(validate_context_schema(duplicate), [])
        self.assertEqual(duplicate["total_cents"], 28000)
        self.assertEqual(len(duplicate["items"]), 2)

    def test_schema_accepts_semantic_errors_but_rejects_structural_errors(self):
        base = self.context()
        for mutate in (lambda c: c.update(total_cents=1),
                       lambda c: c.update(expense_date="2027-01-01"),
                       lambda c: c["handoff"].update(recipient="wrong_app"),
                       lambda c: c["items"].append(deepcopy(c["items"][0])),
                       lambda c: c["evidence"]["items"].update({"INV-A-0": ["NONEXISTENT"]})):
            ctx = deepcopy(base)
            mutate(ctx)
            self.assertEqual(validate_context_schema(ctx), [])
        for mutate in (lambda c: c.update(total_cents=True),
                       lambda c: c.update(expense_date="2027-02-30"),
                       lambda c: c["items"][0].update(amount_cents=1.5),
                       lambda c: c["handoff"]["fields"].update(private_note="leak"),
                       lambda c: c["policy"].update(answer="leak")):
            ctx = deepcopy(base)
            mutate(ctx)
            self.assertTrue(validate_context_schema(ctx))
        self.assertTrue(validate_context_schema(None))

    def test_schema_accepts_valid_set_order_variations(self):
        ctx = self.context()
        ctx["items"].reverse()
        ctx["required_receipt_ids"].reverse()
        ctx["handoff"]["fields"]["items"].reverse()
        self.assertEqual(validate_context_schema(ctx), [])

    def test_unknown_context_modes_are_rejected(self):
        world = fixtures.public_world(fixtures.compile_recipe(recipe()))
        with self.assertRaises(ValueError):
            build_context(world, "invented")


if __name__ == "__main__":
    unittest.main()
