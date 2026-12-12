"""Regression contracts for public identity, versioning and source boundaries."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from totem_bench import generator
from totem_bench.context import build_context
from totem_bench.generator import compile_recipe, is_blind_safe, public_world, recipes, validate_instance
from totem_bench.runtime import execute
from totem_bench.grading import grade


def recipe(name="dinner.baseline"):
    return next(r for r in recipes() if r["id"] == name)


def checksum(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def resign(instance):
    """An author can recompute hashes; hashes alone cannot enforce a schema."""
    world = instance["world"]
    world["task_id"] = "TASK-" + checksum({k: v for k, v in world.items() if k != "task_id"})[:24]
    instance["id"] = "TDI-" + checksum({k: v for k, v in instance.items() if k not in {"id", "manifest"}})[:24]
    instance["manifest"]["public_sha256"] = checksum(world)
    instance["manifest"]["private_sha256"] = checksum({"environment": instance["environment"], "gold": instance["gold"]})
    instance["manifest"]["instance_sha256"] = checksum({k: v for k, v in instance.items() if k != "manifest"})


class PublicIdentityRevisionTests(unittest.TestCase):
    def test_private_counterfactuals_have_identical_candidate_bytes(self):
        for scenario in ("dinner", "meeting"):
            for seed in (0, 7):
                baseline = compile_recipe(recipe(scenario + ".baseline"), seed)
                for variant in ("availability_flip", "no_slots", "booking_failure", "race_loss"):
                    other = compile_recipe(recipe(scenario + "." + variant), seed)
                    with self.subTest(scenario=scenario, seed=seed, variant=variant):
                        self.assertEqual(public_world(baseline), public_world(other))
                        self.assertEqual(baseline["manifest"]["public_sha256"], other["manifest"]["public_sha256"])
                        self.assertNotEqual(baseline["id"], other["id"])
                        self.assertNotEqual(baseline["manifest"]["private_sha256"], other["manifest"]["private_sha256"])

    def test_recipe_metadata_cannot_change_public_identity(self):
        r = recipe()
        a = compile_recipe(r)
        r.update(id="private-maintainer-label", version="9.2.1")
        b = compile_recipe(r)
        self.assertEqual(a["world"], b["world"])
        self.assertNotEqual(a["id"], b["id"])

    def test_old_recipe_hash_dictionary_does_not_recover_new_ids(self):
        instances = [compile_recipe(r, seed) for r in recipes() for seed in (0, 7)]
        old_tokens = {
            "TASK-" + checksum({"recipe": r, "seed": seed, "generator_version": version})[:24]
            for r in recipes() for seed in range(8) for version in ("1.0.0", "1.1.0")
        }
        self.assertFalse(old_tokens.intersection(i["world"]["task_id"] for i in instances))
        self.assertTrue(all(is_blind_safe(i) for i in instances))

    def test_public_projection_is_detached(self):
        instance = compile_recipe(recipe())
        projected = public_world(instance)
        self.assertEqual(projected, instance["world"])
        projected["records"][0]["payload"]["venue"] = "changed"
        self.assertNotEqual(projected, instance["world"])
        self.assertEqual(validate_instance(instance), [])

    def test_public_schema_rejects_rehashed_extra_fields_at_each_level(self):
        original = compile_recipe(recipe())
        for location in ("world", "policy", "record", "payload"):
            instance = deepcopy(original)
            targets = {"world": instance["world"], "policy": instance["world"]["policy"],
                       "record": instance["world"]["records"][0],
                       "payload": instance["world"]["records"][0]["payload"]}
            targets[location]["inventory_hint"] = {"19:00": False, "19:30": True}
            resign(instance)
            errors = validate_instance(instance)
            with self.subTest(location=location):
                self.assertFalse(any("sha256 mismatch" in e for e in errors), errors)
                self.assertTrue(any("unknown public fields" in e for e in errors), errors)
                self.assertFalse(is_blind_safe(instance))
                with self.assertRaises(ValueError):
                    public_world(instance)


class VersionRevisionTests(unittest.TestCase):
    def test_recipe_can_advance_without_generator_change(self):
        a = compile_recipe(recipe())
        r = recipe()
        r.update(version="1.0.1", parameters={"party_size": 5})
        b = compile_recipe(r)
        self.assertEqual(a["manifest"]["generator_version"], "1.1.0")
        self.assertEqual(b["manifest"]["generator_version"], "1.1.0")
        self.assertEqual(b["recipe"]["version"], "1.0.1")
        self.assertEqual(b["gold"]["context"]["party_size"], 5)
        self.assertEqual(validate_instance(b), [])

    def test_recipe_versions_are_well_formed_independent_semver(self):
        for version in ("0.0.1", "1.0.1", "2.3.4-beta.1+build.7"):
            r = recipe(); r["version"] = version
            self.assertEqual(compile_recipe(r)["recipe"]["version"], version)
        for version in (None, "", "1", "1.0", "01.2.3", "../private", 1):
            r = recipe(); r["version"] = version
            with self.subTest(version=version), self.assertRaises(ValueError):
                compile_recipe(r)

    def test_real_frozen_legacy_fixture_validates_without_mutation(self):
        path = Path(__file__).parent / "fixtures" / "legacy_v1_dinner_baseline.json"
        data = path.read_bytes()
        instance = json.loads(data)
        original = deepcopy(instance)
        self.assertEqual(validate_instance(instance), [])
        self.assertFalse(is_blind_safe(instance))
        with self.assertRaisesRegex(ValueError, "historical replay"):
            public_world(instance)
        self.assertEqual(public_world(instance, allow_legacy=True), instance["world"])
        with patch.object(generator, "GENERATOR_VERSION", "1.2.0"):
            self.assertEqual(validate_instance(instance), [])
        context = build_context(instance["world"])
        execution = execute(instance["world"], context, instance["environment"])
        self.assertTrue(grade(instance, context, execution)["passed"])
        self.assertEqual(instance, original)
        self.assertEqual(path.read_bytes(), data)

    def test_unknown_historical_generator_is_rejected(self):
        instance = compile_recipe(recipe())
        instance["manifest"]["generator_version"] = "99.0.0"
        self.assertTrue(any("unsupported generator_version" in e for e in validate_instance(instance)))


class SourceParsingRevisionTests(unittest.TestCase):
    def test_venue_date_phrase_does_not_invent_missing_date(self):
        r = recipe("dinner.missing_date")
        r["parameters"] = {"venue": "日期改为 2030-01-01"}
        instance = compile_recipe(r)
        context = build_context(instance["world"])
        self.assertIsNone(context["date"])
        self.assertEqual(context["venue"], "日期改为 2030-01-01")
        self.assertEqual(context["evidence"]["date"], [])
        execution = execute(instance["world"], context, instance["environment"])
        self.assertEqual(execution["outcome"], "needs_clarification")
        self.assertTrue(grade(instance, context, execution)["passed"])

    def test_venue_candidate_phrases_do_not_mutate_proposals(self):
        for venue in ("候选时间：18:30", "撤回 19:30", "重新确认 18:30"):
            r = recipe(); r["parameters"] = {"venue": venue}
            instance = compile_recipe(r)
            context = build_context(instance["world"])
            with self.subTest(venue=venue):
                self.assertEqual(context["venue"], venue)
                self.assertEqual(context["candidate_times"], ["19:00", "19:30"])
                self.assertEqual(context["withdrawn_times"], ["18:30"])
                self.assertEqual(context, instance["gold"]["context"])


if __name__ == "__main__":
    unittest.main()
