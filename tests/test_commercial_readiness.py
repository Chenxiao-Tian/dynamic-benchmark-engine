"""The full engineering handoff must remain distinct from product approval."""
from pathlib import Path
import tempfile
import unittest

from scripts.run_commercial_readiness import run
from totem_bench.release_gate import read, sha


class CommercialReadinessTests(unittest.TestCase):
    def test_fresh_reproduction_reviewer_handoff_audit_and_restore(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "new"
            summary = run(out)
            self.assertEqual(summary["status"], "engineering_verification_passed")
            self.assertEqual(summary["counts"]["additional_engineering_campaign_attempts"], 12)
            self.assertEqual(summary["counts"]["temporal_review_sessions"], 10)
            self.assertEqual(summary["counts"]["temporal_review_answers"], 0)
            self.assertFalse(summary["commercial_release_approved"])
            self.assertEqual(summary["independent_human_reviews"], 0)
            self.assertEqual(summary["real_totem_calls"], 0)
            self.assertTrue(summary["local_restore_passed"])
            for domain in ("rescheduling", "expense"):
                self.assertTrue(read(out / "audits" / (domain + ".json"))["machine_checks_passed"])
                negative = read(out / "audits" / (domain + ".negative_control_not_product.json"))
                self.assertFalse(negative["machine_checks_passed"])
            manifest = read(out / "HASH_MANIFEST.json")
            for name, expected in manifest["files"].items():
                self.assertEqual(sha(out / name), expected)
            with self.assertRaises(ValueError):
                run(out)


if __name__ == "__main__":
    unittest.main()
