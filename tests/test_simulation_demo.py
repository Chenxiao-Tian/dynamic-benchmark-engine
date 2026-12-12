"""Focused checks for demo evidence binding and refusal to overwrite artifacts."""
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest

from scripts import run_simulation_demo as demo
from totem_bench.core import read_json
from totem_bench.phase1 import sha256_file


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href")


class SimulationDemoTests(unittest.TestCase):
    def test_actual_attempts_counterfactuals_and_offline_evidence_are_bound(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "demo"
            summary = demo.run(out)
            self.assertEqual(summary["attempts_total"], 12)
            self.assertEqual(summary["graded_runs"], 12)
            self.assertEqual(summary["status_counts"], {"finished": 12})
            self.assertEqual(summary["existing_recipe_count"], 4)
            self.assertEqual(summary["unique_public_inputs"], 3)
            self.assertEqual(summary["new_independent_task_count"], 0)
            self.assertEqual(summary["real_totem_calls"], 0)
            self.assertEqual(summary["human_reviewed_cases"], 0)
            self.assertTrue(summary["verification"]["passed"])
            self.assertFalse(summary["domain_scores_averaged"])
            self.assertEqual([c["reference"]["selected_time"] for c in summary["cases"][:2]], ["18:30", "19:30"])
            self.assertEqual([c["reference"]["tool_calls"] for c in summary["cases"]], [5, 7, 0, 3])
            self.assertTrue(all(c["reference"]["grade"]["passed"] for c in summary["cases"]))
            self.assertFalse(summary["cases"][2]["reference"]["grade"]["business_success"])
            for domain, count in (("rescheduling", 9), ("expense", 3)):
                campaign = read_json(out / "campaigns" / domain / "results.json")
                self.assertEqual(campaign["summary"]["attempts_total"], count)
                self.assertEqual(campaign["config"]["purpose"], "framework_verification")
                self.assertEqual(campaign["config"]["repetitions"], 1)
                self.assertTrue(all(arm["role"] == "diagnostic" for arm in campaign["config"]["arms"]))
                case_by_instance = {case["instance_id"]: case for case in summary["cases"]}
                runs = {run["run_id"]: run for run in campaign["runs"]}
                for row in campaign["rows"]:
                    case = case_by_instance[row["instance_id"]]
                    base = out / case["evidence_directory"]
                    public = read_json(base / "public.json")
                    self.assertFalse({"gold", "environment", "recipe", "manifest"} & set(public))
                    record = base / row["label"]
                    for key in ("context", "execution", "grade"):
                        self.assertEqual(read_json(record / (key + ".json")), runs[row["run_id"]][key])
                    self.assertEqual(read_json(record / "trace.json"), runs[row["run_id"]]["execution"]["trace"])
                    self.assertEqual(read_json(record / "measurement.json"), row)
                    self.assertIn(row["attempt_id"], (record / "trace.md").read_text(encoding="utf-8"))
                    self.assertIsNone(row["usage"]["input_tokens"])
                    self.assertIsNone(row["usage"]["cost_usd"])
            for mode in demo.MODES["rescheduling"]:
                left = out / "cases/dinner.reinstated" / mode / "context.json"
                right = out / "cases/dinner.reinstated_race" / mode / "context.json"
                self.assertEqual(left.read_bytes(), right.read_bytes())
            parser = _Links()
            parser.feed((out / "index.html").read_text(encoding="utf-8"))
            self.assertGreater(len(parser.links), 50)
            for link in parser.links:
                path = (out / link).resolve()
                self.assertIn(out, path.parents)
                self.assertTrue(path.is_file(), link)
            manifest = read_json(out / "HASH_MANIFEST.json")["files"]
            actual = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file() and p.name != "HASH_MANIFEST.json"}
            self.assertEqual(set(manifest), actual)
            for name, digest in manifest.items():
                self.assertEqual(sha256_file(out / name), digest, name)

    def test_existing_even_empty_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            existing = Path(temp)
            with self.assertRaisesRegex(ValueError, "new output directory"):
                demo.run(existing)
            self.assertEqual(list(existing.iterdir()), [])
            sentinel = existing / "existing.txt"
            sentinel.write_bytes(b"frozen evidence")
            with self.assertRaises(ValueError):
                demo.run(existing)
            self.assertEqual(sentinel.read_bytes(), b"frozen evidence")
            self.assertEqual(list(existing.iterdir()), [sentinel])


if __name__ == "__main__":
    unittest.main()
