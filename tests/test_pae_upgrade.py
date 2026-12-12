"""Protect the concrete frozen-source integrity failures found in review."""
from pathlib import Path
import tempfile
import unittest

from scripts.run_pae_upgrade import run, sha, verify_source, write


class FrozenUpgradeSourceTests(unittest.TestCase):
    def source(self, root):
        source = Path(root) / "frozen"
        for relative in ("summary.json", "source_manifest.json",
                         "campaigns/rescheduling/results.json", "campaigns/expense/results.json"):
            path = source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            write(path, {"test_fixture": relative})
        files = {str(p.relative_to(source)): sha(p) for p in source.rglob("*") if p.is_file()}
        write(source / "HASH_MANIFEST.json", {"files": files})
        return source, files

    def test_manifest_must_cover_both_actual_analysis_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            source, files = self.source(folder)
            self.assertTrue(verify_source(source)["passed"])
            del files["campaigns/expense/results.json"]
            write(source / "HASH_MANIFEST.json", {"files": files})
            with self.assertRaisesRegex(ValueError, "every required"):
                verify_source(source)

    def test_added_file_breaks_frozen_directory_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            source, _ = self.source(folder)
            (source / "unexpected.txt").write_text("not covered")
            with self.assertRaisesRegex(ValueError, "file set"):
                verify_source(source)

    def test_output_inside_frozen_source_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as folder:
            source, _ = self.source(folder)
            before = verify_source(source)
            output = source / "new-analysis"
            with self.assertRaisesRegex(ValueError, "outside"):
                run(output, source)
            self.assertFalse(output.exists())
            self.assertEqual(before, verify_source(source))


if __name__ == "__main__":
    unittest.main()
