from pathlib import Path
import tempfile
import unittest

from totem_bench.analysis import analyse_campaign
from totem_bench.calibration import controls, evaluate_control


class FailureAttributionTests(unittest.TestCase):
    def test_critical_failure_cannot_be_labelled_correct_noncompletion(self):
        control = next(c for c in controls() if c.id == "R-regression-na-forged-update-missing-date")
        evaluated = evaluate_control(control)
        grade = evaluated["grade"]
        self.assertFalse(grade["passed"])
        self.assertTrue(grade["context_pass"])
        self.assertTrue(grade["task_pass"])
        self.assertIn("unverified_context_update", grade["critical_failures"])
        report = {"summary": {"purpose": "framework_verification"}, "rows": [{
            "attempt_id": "injected", "instance_id": "fixture", "arm": "A", "grade": grade,
            "status": "finished", "artifact_directory": "missing", "failed_checks": []}]}
        with tempfile.TemporaryDirectory() as out:
            analysis = analyse_campaign(report, artifact_root=Path(out))
        self.assertEqual(analysis["observation_categories"], {"critical_failure": 1})


if __name__ == "__main__":
    unittest.main()
