"""Keep the complete meeting handoff bound to its four actual evidence sections."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_meeting_delivery as delivery


class MeetingDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = tempfile.TemporaryDirectory()
        cls.root = Path(cls.workspace.name)
        cls.output = cls.root / "fresh"
        cls.summary = delivery.run(cls.output)
        cls.sections = {key: cls.output / key for key in ("baseline", "shared", "composition", "upgrade")}

    @classmethod
    def tearDownClass(cls):
        cls.workspace.cleanup()

    def verify(self, **replacements):
        paths = dict(self.sections, **replacements)
        return delivery.verify_sections(paths["baseline"], paths["shared"], paths["composition"], paths["upgrade"])

    def copied(self, section, name):
        target = self.root / name
        shutil.copytree(self.sections[section], target)
        return target

    def rehash(self, root):
        """Keep the test's byte manifest valid so semantic failures are exercised."""
        delivery.write(root / "HASH_MANIFEST.json", {"hash": "sha256", "files": {
            path.relative_to(root).as_posix(): delivery.sha(path)
            for path in sorted(root.rglob("*")) if path.is_file() and path != root / "HASH_MANIFEST.json"
        }})

    def test_complete_fresh_run_and_existing_evidence_refusal(self):
        self.assertEqual(self.summary["status"], "finished")
        self.assertTrue(self.summary["verification"]["passed"])
        self.assertEqual(self.summary["reproduction_mode"], "fresh_reproduction")
        self.assertFalse(self.summary["historical_review_index_copied"])
        counts = self.summary["counts"]
        self.assertEqual(counts["baseline"]["campaign_attempts"], 12)
        self.assertEqual(counts["composition"]["reference_checks"], 15)
        self.assertEqual(counts["composition"]["invalid_rejection_controls"], 4)
        self.assertEqual(counts["shared"]["new_campaign_attempts"], 0)
        self.assertEqual(counts["shared"]["new_context_generations"], 0)
        self.assertEqual(counts["shared"]["new_simulator_executions"], 0)
        self.assertEqual(counts["upgrade"]["temporal"]["episode_attempts"], 40)
        self.assertEqual(counts["upgrade"]["temporal"]["checkpoint_attempts"], 120)
        manifest_before = delivery.sha(self.output / "HASH_MANIFEST.json")
        delivery.verify_manifest(self.output, {"summary.json", "verification.json", "source_manifest.json", "index.html"})
        with self.assertRaisesRegex(ValueError, "new output directory"):
            delivery.run(self.output)
        self.assertEqual(manifest_before, delivery.sha(self.output / "HASH_MANIFEST.json"))

        # All four sections may be relocated together without changing evidence identities.
        renamed = self.root / "renamed-evidence"
        shutil.copytree(self.output, renamed)
        locations = []
        for key, name in zip(self.sections, ("business", "common-data", "assembly", "context-update")):
            (renamed / key).rename(renamed / name)
            locations.append(renamed / name)
        self.assertTrue(delivery.verify_sections(*locations)["passed"])

    def test_missing_shared_or_composition_and_unlisted_files_cannot_be_ready(self):
        for section in ("shared", "composition"):
            with self.subTest(section=section):
                result = self.verify(**{section: self.root / ("absent-" + section)})
                self.assertFalse(result["passed"])
                self.assertFalse(result["checks"][section + "_manifest"])
                self.assertIsNone(result["counts"][section])
        extra = self.copied("shared", "shared-extra-file")
        (extra / "unlisted.txt").write_text("not in its manifest", encoding="utf-8")
        self.assertFalse(self.verify(shared=extra)["checks"]["shared_manifest"])

    def test_source_binding_conflict_cannot_be_hidden_by_valid_section_hashes(self):
        shared = self.copied("shared", "shared-wrong-baseline")
        for filename in ("summary.json", "dataset-manifest.json"):
            value = delivery.read(shared / filename)
            value["source_manifest_sha256"] = "0" * 64
            delivery.write(shared / filename, value)
        self.rehash(shared)
        result = self.verify(shared=shared)
        self.assertTrue(result["checks"]["shared_manifest"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["shared_source_matches_baseline"])

        upgrade = self.copied("upgrade", "upgrade-wrong-baseline")
        value = delivery.read(upgrade / "summary.json")
        value["source_before"]["manifest_sha256"] = "0" * 64
        value["source_after"]["manifest_sha256"] = "0" * 64
        delivery.write(upgrade / "summary.json", value)
        self.rehash(upgrade)
        result = self.verify(upgrade=upgrade)
        self.assertTrue(result["checks"]["upgrade_manifest"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["upgrade_source_matches_baseline"])

    def test_failed_child_summary_or_exception_preserves_failure(self):
        composition = self.copied("composition", "composition-failed")
        value = delivery.read(composition / "summary.json")
        value["passed"] = False
        delivery.write(composition / "summary.json", value)
        self.rehash(composition)
        result = self.verify(composition=composition)
        self.assertTrue(result["checks"]["composition_manifest"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["composition_gates"])

        upgrade = self.copied("upgrade", "upgrade-failed")
        value = delivery.read(upgrade / "summary.json")
        value["status"] = "failed"
        delivery.write(upgrade / "summary.json", value)
        self.rehash(upgrade)
        result = self.verify(upgrade=upgrade)
        self.assertTrue(result["checks"]["upgrade_manifest"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["upgrade_gates"])

        failed_output = self.root / "interrupted-run"
        with patch.object(delivery.run_simulation_demo, "run", return_value=None), \
                patch.object(delivery.build_shared_contract_sample, "build", side_effect=ValueError("injected shared failure")):
            with self.assertRaisesRegex(ValueError, "injected shared failure"):
                delivery.run(failed_output)
        failed = delivery.read(failed_output / "summary.json")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"]["stage"], "shared")
        self.assertFalse(failed["verification"]["passed"])
        delivery.verify_manifest(failed_output, {"summary.json", "verification.json", "source_manifest.json", "index.html"})


if __name__ == "__main__":
    unittest.main()
