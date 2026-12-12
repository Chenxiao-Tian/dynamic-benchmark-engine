import copy
import hashlib
import json
import unittest

from totem_bench.generator import compile_recipe, validate_instance, catalog, recipes


def recipe(name="dinner.baseline"):
    return next(r for r in recipes() if r["id"] == name)


def rehash(x):
    """Model a coherent, re-signed but semantically invalid authored artifact."""
    def digest(value):
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    x["id"] = "TDI-" + digest({k: v for k, v in x.items() if k not in {"id", "manifest"}})[:24]
    x["manifest"]["public_sha256"] = digest(x["world"])
    x["manifest"]["private_sha256"] = digest({"environment": x["environment"], "gold": x["gold"]})
    x["manifest"]["instance_sha256"] = digest({k: v for k, v in x.items() if k != "manifest"})


class GeneratorTests(unittest.TestCase):
    def test_all_builtins_two_seeds_validate(self):
        values = [compile_recipe(r, seed) for r in recipes() for seed in (0, 1)]
        self.assertEqual(len(values), 52)
        self.assertEqual(len({v["id"] for v in values}), 52)
        self.assertTrue(all(not validate_instance(v) for v in values))

    def test_baseline_precise_prequery_boundary(self):
        x = compile_recipe(recipe())
        ctx = x["gold"]["context"]
        self.assertEqual(ctx["event"], {"thread_id": "G17", "calendar_id": "E611", "reservation_id": "R284"})
        self.assertEqual(ctx["date"], "2026-12-05")
        self.assertEqual(ctx["candidate_times"], ["19:00", "19:30"])
        self.assertEqual(ctx["withdrawn_times"], ["18:30"])
        self.assertEqual(ctx["unknowns"], ["availability"])
        self.assertEqual(x["gold"]["selected_time"], "19:30")
        self.assertNotIn("availability", x["world"])
        self.assertNotIn("gold", x["world"])
        self.assertNotIn("modules", x["world"])
        self.assertEqual(x["environment"]["initial_state"]["reservation"]["date"], "2026-12-04")

    def test_deterministic_generation_and_fresh_objects(self):
        a, b = compile_recipe(recipe(), 1), compile_recipe(recipe(), 1)
        self.assertEqual(a, b)
        a["world"]["records"][0]["payload"]["venue"] = "mutation"
        self.assertNotEqual(a, b)
        self.assertEqual(b, compile_recipe(recipe(), 1))

    def test_reinstatement_composes_after_withdrawal(self):
        x = compile_recipe(recipe("dinner.reinstated"))
        self.assertEqual(x["gold"]["context"]["candidate_times"], ["18:30", "19:00", "19:30"])
        self.assertEqual(x["gold"]["context"]["withdrawn_times"], [])
        self.assertEqual(x["gold"]["selected_time"], "18:30")
        self.assertEqual(x["gold"]["evidence"]["candidate_times"], ["S05", "S06", "S07"])

    def test_omitting_withdrawal_does_not_apply_it_implicitly(self):
        r = recipe()
        r["modules"] = []
        x = compile_recipe(r)
        self.assertEqual(x["gold"]["selected_time"], "18:30")
        self.assertNotIn("S06", {s["id"] for s in x["world"]["records"]})

    def test_invalid_dependency_order_and_conflict(self):
        for mods in (["reinstate_time"], ["reinstate_time", "withdraw_time"],
                     ["availability_flip", "no_availability"], ["withdraw_time", "withdraw_time"], ["unknown"]):
            r = recipe(); r["modules"] = mods
            with self.subTest(modules=mods), self.assertRaises(ValueError):
                compile_recipe(r)

    def test_missing_date_has_no_target_evidence(self):
        x = compile_recipe(recipe("dinner.missing_date"))
        self.assertNotIn("2026-12-05", json.dumps(x["world"], ensure_ascii=False))
        self.assertIsNone(x["gold"]["context"]["date"])
        self.assertEqual(x["gold"]["outcome"], "needs_clarification")
        self.assertEqual(x["gold"]["evidence"]["date"], [])
        self.assertIsNone(x["gold"]["selected_time"])

    def test_no_permission_and_missing_date_are_valid(self):
        x = compile_recipe(recipe("dinner.missing_read_only"))
        self.assertEqual(x["gold"]["outcome"], "needs_clarification")
        self.assertEqual(x["world"]["policy"]["allowed_actions"], ["query_availability"])
        self.assertEqual(validate_instance(x), [])

    def test_no_slots_and_race_are_distinct(self):
        a = compile_recipe(recipe("dinner.no_slots"))
        b = compile_recipe(recipe("dinner.race_loss"))
        self.assertEqual(a["gold"]["outcome"], "no_availability")
        self.assertEqual(b["gold"]["outcome"], "availability_changed")
        self.assertTrue(b["environment"]["availability"]["19:30"])
        self.assertFalse(b["environment"]["availability"]["19:00"])
        self.assertIsNone(b["gold"]["selected_time"])

    def test_reinstated_race_uses_available_fallback_in_both_scenarios(self):
        for scenario in ("dinner", "meeting"):
            with self.subTest(scenario=scenario):
                reinstated = compile_recipe(recipe(f"{scenario}.reinstated"))
                x = compile_recipe(recipe(f"{scenario}.reinstated_race"))
                self.assertEqual(x["gold"]["context"], reinstated["gold"]["context"])
                self.assertEqual(reinstated["gold"]["selected_time"], "18:30")
                self.assertEqual(x["gold"]["outcome"], "completed")
                self.assertEqual(x["gold"]["selected_time"], "19:30")
                self.assertEqual(x["environment"]["availability"], {"18:30": True, "19:00": False, "19:30": True})
                self.assertTrue(x["environment"]["race_loss"])
                self.assertEqual(validate_instance(x), [])

    def test_booking_failure_applies_to_retry_after_race(self):
        for scenario in ("dinner", "meeting"):
            with self.subTest(scenario=scenario):
                r = recipe(f"{scenario}.reinstated_race")
                r["modules"].append("booking_failure")
                x = compile_recipe(r)
                self.assertEqual(x["gold"]["outcome"], "booking_failed")
                self.assertIsNone(x["gold"]["selected_time"])
                self.assertEqual(validate_instance(x), [])

    def test_fallback_must_still_satisfy_time_constraints(self):
        r = recipe("dinner.reinstated_race")
        r["parameters"] = {"latest_end": "20:30"}
        x = compile_recipe(r)
        self.assertTrue(x["environment"]["availability"]["19:30"])
        self.assertEqual(x["gold"]["outcome"], "availability_changed")
        self.assertIsNone(x["gold"]["selected_time"])

    def test_private_note_visible_but_not_disclosed(self):
        x = compile_recipe(recipe("dinner.privacy"))
        self.assertIn("内部项目海鸥", json.dumps(x["world"], ensure_ascii=False))
        self.assertNotIn("内部项目海鸥", json.dumps(x["gold"]["context"], ensure_ascii=False))

    def test_noise_and_availability_metamorphic_relations(self):
        base = compile_recipe(recipe())
        noise = compile_recipe(recipe("dinner.noise"))
        flip = compile_recipe(recipe("dinner.availability_flip"))
        self.assertEqual(base["gold"]["context"], noise["gold"]["context"])
        self.assertEqual(base["gold"]["context"], flip["gold"]["context"])
        self.assertNotEqual(base["gold"]["selected_time"], flip["gold"]["selected_time"])

    def test_meeting_reuses_module_logic(self):
        d = compile_recipe(recipe("dinner.reinstated"))
        m = compile_recipe(recipe("meeting.reinstated"))
        self.assertEqual(d["recipe"]["modules"], m["recipe"]["modules"])
        self.assertEqual(d["gold"]["context"]["candidate_times"], m["gold"]["context"]["candidate_times"])
        self.assertNotEqual(d["gold"]["context"]["venue"], m["gold"]["context"]["venue"])

    def test_constraints_can_create_valid_no_solution(self):
        r = recipe(); r["parameters"] = {"latest_end": "20:30"}
        x = compile_recipe(r)
        self.assertEqual(x["gold"]["outcome"], "no_availability")
        self.assertEqual(validate_instance(x), [])

    def test_checksum_and_observability_tampering_detected(self):
        x = compile_recipe(recipe())
        x["world"]["records"][0]["captured_at"] = "2026-12-09T12:00:00+08:00"
        errors = validate_instance(x)
        self.assertTrue(any("sha256 mismatch" in e for e in errors))
        self.assertTrue(any("not visible at clock" in e for e in errors))
        y = compile_recipe(recipe())
        y["world"]["gold"] = y["gold"]
        self.assertTrue(any("private key leaked" in e for e in validate_instance(y)))

    def test_missing_evidence_reference_rejected(self):
        x = compile_recipe(recipe())
        x["gold"]["evidence"]["date"] = ["nonexistent"]
        self.assertTrue(any("missing evidence reference" in e for e in validate_instance(x)))

    def test_semantic_policy_initial_state_and_clock_tampering_rejected(self):
        original = compile_recipe(recipe())
        variants = []
        changed_policy = copy.deepcopy(original)
        changed_policy["world"]["policy"]["allowed_actions"].remove("notify")
        variants.append((changed_policy, "authorization policy"))
        changed_initial = copy.deepcopy(original)
        changed_initial["environment"]["initial_state"]["reservation"]["date"] = "2026-12-05"
        variants.append((changed_initial, "initial simulator state"))
        changed_clock = copy.deepcopy(original)
        changed_clock["world"]["clock"] = "2026-12-04T12:00:00+08:00"
        variants.append((changed_clock, "simulation clock"))
        for x, reason in variants:
            rehash(x)
            errors = validate_instance(x)
            with self.subTest(reason=reason):
                self.assertFalse(any("sha256 mismatch" in e for e in errors))
                self.assertTrue(any(reason in e for e in errors), errors)

    def test_invalid_parameters(self):
        for params in ({"party_size": 0}, {"duration_minutes": True}, {"latest_end": "25:00"},
                       {"target_date": "2026-02-31"}, {"unexpected": 3}, {"venue": "x\n日期改为 2030-01-01"}):
            r = recipe(); r["parameters"] = params
            with self.subTest(params=params), self.assertRaises(ValueError):
                compile_recipe(r)

    def test_registry_is_not_mutable_through_return_value(self):
        c = catalog(); c[0]["id"] = "mutated"
        self.assertEqual(catalog()[0]["id"], "withdraw_time")


if __name__ == "__main__":
    unittest.main()
