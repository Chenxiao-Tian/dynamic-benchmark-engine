"""Alignment handoff: run actual development cases and reject tampering."""
from pathlib import Path
from copy import deepcopy
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts import prepare_alignment_review as handoff
from scripts import run_meeting_delivery as meeting


class AlignmentHandoffTests(unittest.TestCase):
    def test_actual_handoff_and_negative_controls(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source, out = base / "reproduction", base / "handoff"
            meeting.run(source)
            original = handoff.sha(source / "HASH_MANIFEST.json")
            result = handoff.prepare(source, out)
            self.assertEqual(result["public_worlds"], 3)
            self.assertEqual(result["independent_human_reviews"], 0)
            self.assertEqual(result["real_totem_calls"], 0)
            self.assertEqual(result["team_acceptance"], "pending")
            self.assertEqual(result["temporal_stage_A_export"], "not_in_this_static_packet")
            self.assertEqual(result["export_version"], handoff.EXPORT_VERSION)
            self.assertEqual(handoff.sha(source / "HASH_MANIFEST.json"), original)
            contrast = handoff.read(out / "composition_contrast.maintainer.json")
            self.assertEqual(contrast["public_worlds"], 2)
            self.assertEqual(contrast["rows"]["D12"]["outcome"], "availability_changed")
            self.assertEqual(contrast["rows"]["D13"]["selected_time"], "19:30")
            packet = out / "reviewer_world_only"
            manifest = handoff.read(packet / "manifest.json")
            allowed = {"README.md", "PROTOCOL.md", "manifest.json"}
            self.assertEqual((packet / "PROTOCOL.md").read_text(), handoff.REVIEW_PROTOCOL)
            self.assertEqual(manifest["protocol_sha256"], handoff.sha(packet / "PROTOCOL.md"))
            for world in manifest["worlds"]:
                tid = world["task_id"]
                allowed.update({f"{tid}/world.json", f"{tid}/answer.json"})
                self.assertEqual(handoff.sha(packet / tid / "world.json"), world["sha256"])
                self.assertIsNone(handoff.read(packet / tid / "answer.json")["current_facts"])
                self.assertIsNone(handoff.read(packet / tid / "answer.json")["reviewer"])
                self.assertIsNone(handoff.read(packet / tid / "answer.json")["context"])
                self.assertNotIn(tid, handoff.REVIEW_PROTOCOL)
            self.assertEqual({p.relative_to(packet).as_posix() for p in packet.rglob("*") if p.is_file()}, allowed)
            for path, digest in manifest["files"].items():
                self.assertEqual(handoff.sha(packet / path), digest)
            provenance = handoff.read(out / "source_manifest.maintainer.json")
            self.assertEqual(provenance["files"]["scripts/prepare_alignment_review.py"],
                             handoff.sha(Path(handoff.__file__)))
            self.assertEqual(provenance["source_evidence_manifest_sha256"], original)
            handoff.verify_manifest(out, {"summary.maintainer.json", "source_manifest.maintainer.json",
                                         "composition_contrast.maintainer.json", "reviewer_world_only/manifest.json"})
            with self.assertRaises(ValueError):
                handoff.prepare(source, out)
            with self.assertRaises(ValueError):
                handoff.prepare(source, source / "unsafe")
            # A hidden-only variant must not expose a different initial Context.
            tampered = source / "composition/cases/D13/context.json"
            context = handoff.read(tampered)
            context["unexpected_field"] = "future_state"
            handoff.write(tampered, context)
            with self.assertRaisesRegex(ValueError, "different initial Context"):
                handoff.composition_contrast(source / "composition")
            with self.assertRaisesRegex(ValueError, "four-section verification failed"):
                handoff.prepare(source, base / "rejected")
            self.assertFalse((base / "rejected").exists())

    def test_failed_or_contradictory_top_summary_is_not_ready(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "source"
            meeting.run(source)
            for field, value in (("status", "failed"), ("real_totem_calls", 1),
                                 ("counts", {}), ("verification", {"passed": True})):
                with self.subTest(field=field):
                    variant = base / ("variant-" + field)
                    shutil.copytree(source, variant)
                    summary = handoff.read(variant / "summary.json")
                    summary[field] = value
                    handoff.write(variant / "summary.json", summary)
                    self.rehash_top(variant)
                    with self.assertRaises(ValueError):
                        handoff.prepare(variant, base / ("rejected-" + field))
                    self.assertFalse((base / ("rejected-" + field)).exists())

    @staticmethod
    def rehash_top(root):
        handoff.write(root / "HASH_MANIFEST.json", {"hash": "sha256", "files": {
            p.relative_to(root).as_posix(): handoff.sha(p) for p in sorted(root.rglob("*"))
            if p.is_file() and p != root / "HASH_MANIFEST.json"}})

    def test_strict_json_rejects_duplicate_keys_and_nonfinite_numbers(self):
        for raw in (b'{"status":"failed","status":"finished"}', b'{"x":NaN}',
                    b'{"x":Infinity}', b'{"x":1e999}', b'{"nested":{"x":1,"x":2}}',
                    b'\xff'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                handoff.strict_json(raw)
        self.assertEqual(handoff.strict_json(b'{"count":0,"ratio":0.5}'), {"count": 0, "ratio": 0.5})
        with patch.object(handoff, "MAX_JSON_BYTES", 2), self.assertRaisesRegex(ValueError, "size limit"):
            handoff.strict_json(b'{"x":0}')

    def test_closed_public_schema_and_public_only_identity(self):
        from totem_bench.generator import compile_recipe, public_world, recipes
        from totem_bench.domains import expense_fixtures
        worlds = [public_world(compile_recipe(recipes()[0])),
                  expense_fixtures.public_world(expense_fixtures.compile_recipe(expense_fixtures.recipes()[0]))]
        for world in worlds:
            handoff.validate_public_world(world)
            for location in ("world", "policy", "record", "payload"):
                corrupted = deepcopy(world)
                target = {"world": corrupted, "policy": corrupted["policy"],
                          "record": corrupted["records"][0], "payload": corrupted["records"][0]["payload"]}[location]
                target["private_future_answer"] = "must not reach reviewer"
                with self.subTest(domain=world.get("scenario", "rescheduling"), location=location):
                    with self.assertRaisesRegex(ValueError, "closed schema"):
                        handoff.validate_public_world(corrupted)
            renamed = deepcopy(world)
            renamed["task_id"] = "TASK-" + "0" * 24
            with self.assertRaisesRegex(ValueError, "Task ID"):
                handoff.validate_public_world(renamed)

    def test_ambiguous_json_in_unreferenced_source_is_rejected_after_rehash(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base / "source"
            meeting.run(source)
            # A hash-consistent sidecar must not smuggle two incompatible JSON
            # interpretations into a packet treated as verified evidence.
            (source / "metadata.json").write_bytes(b'{"reviewed":false,"reviewed":true}')
            self.rehash_top(source)
            with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                handoff.prepare(source, base / "rejected")
            self.assertFalse((base / "rejected").exists())


if __name__ == "__main__":
    unittest.main()
