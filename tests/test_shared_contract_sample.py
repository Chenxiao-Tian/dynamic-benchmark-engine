"""Privacy boundaries and frozen-source checks for the draft projection export."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class SharedContractSampleTests(unittest.TestCase):
    def test_views_preserve_data_and_separate_candidate_answers(self):
        demo, exporter = module("run_simulation_demo"), module("build_shared_contract_sample")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.run(root / "source")
            summary = exporter.build(root / "source", root / "export")
            self.assertEqual(summary["unique_public_worlds"], 3)
            self.assertEqual(summary["new_simulator_executions"], 0)
            self.assertTrue(summary["snapshot_checks_passed"])
            for folder in (root / "export/shared_public").iterdir():
                files = {p.name for p in folder.iterdir()}
                self.assertEqual(files, {"world.json", "input-envelope.json", "review-template.json"})
                world = json.loads((folder / "world.json").read_text())
                envelope = json.loads((folder / "input-envelope.json").read_text())
                for value in (world, envelope):
                    self.assertNotIn("gold", value)
                    self.assertNotIn("context", value)
                    self.assertNotIn("recipe", value)
                self.assertIsNone(envelope["permission"]["expires_at"])
                self.assertEqual(envelope["permission"]["lifecycle_support"], "not_modeled")
                consumer = json.loads((root / "export/views/consumer_inputs" / (folder.name + ".json")).read_text())
                self.assertEqual(set(consumer["fields"]), set(envelope["brief"]["required_fields"]))
                self.assertNotIn("records", consumer)
                self.assertNotIn("context", consumer)
                self.assertEqual(consumer["delivery_status"], "prepared_only_not_sent")
            with self.assertRaises(ValueError):
                exporter.build(root / "source", root / "export")

    def test_tampered_frozen_evidence_is_rejected(self):
        demo, exporter = module("run_simulation_demo"), module("build_shared_contract_sample")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            demo.run(root / "source")
            public = root / "source/cases/dinner.reinstated/public.json"
            public.write_text(public.read_text() + "\n")
            with self.assertRaisesRegex(ValueError, "integrity mismatch"):
                exporter.build(root / "source", root / "export")
            self.assertFalse((root / "export").exists())


if __name__ == "__main__":
    unittest.main()
