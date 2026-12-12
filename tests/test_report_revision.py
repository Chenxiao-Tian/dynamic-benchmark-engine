"""A report must not relabel or mix the evaluator behind the displayed scores."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from totem_bench.cli import _evaluation_policy, evaluate_instance
from totem_bench.generator import catalog, compile_recipe, recipes
from totem_bench.report import render_report


class ReportPolicyTests(unittest.TestCase):
    def fixture(self):
        instance = compile_recipe(recipes()[0])
        context, execution, grade = evaluate_instance(instance)
        run = {'id': 'run-test', 'instance_id': instance['id'], 'mode': 'reference',
               'run_kind': 'framework_verification', 'context': context, 'execution': execution,
               'grade': grade, 'config': {'controller': 'fixed-controller-v1'}}
        return {'generated_at': '2026-11-29T00:00:00Z', 'instances': [instance],
                'components': catalog(), 'runs': [run], 'attempts': [],
                'summary': {'evaluation': _evaluation_policy(), 'engine_version': '1.1.0',
                            'scenarios': ['dinner'], 'instances': 1, 'components': len(catalog()),
                            'runs': 1, 'suite': {'version': 'test'}, 'modes': {}}}

    def test_mixed_evaluator_report_is_rejected_before_output(self):
        report = self.fixture()
        second = deepcopy(report['runs'][0])
        second['grade']['evaluator_version'] = '2.0.0'
        report['runs'].append(second)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'report.html'
            with self.assertRaises(ValueError):
                render_report(report, out)
            self.assertFalse(out.exists())

    def test_declared_policy_cannot_relabel_selected_scores(self):
        for key in ['evaluator_version', 'score_profile', 'controller']:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                report = self.fixture()
                report['summary']['evaluation'][key] = 'false-label'
                with self.assertRaises(ValueError):
                    render_report(report, Path(tmp) / 'report.html')

    def test_empty_failed_campaign_has_no_fabricated_score(self):
        report = self.fixture()
        report['runs'] = []
        report['summary']['runs'] = 0
        report['attempts'] = [{'attempt_id': 'attempt-test', 'status': 'invalid_output',
            'mode': 'external_context', 'config': {}, 'error': {'message': 'null Context'}}]
        before = deepcopy(report)
        with tempfile.TemporaryDirectory() as tmp:
            out = render_report(report, Path(tmp) / 'report.html')
            html = out.read_text()
            self.assertIn('null Context', html)
            self.assertIn('"runs":[]', html)
            self.assertIn('id="attempt-table"', html)
        self.assertEqual(report, before)


if __name__ == '__main__':
    unittest.main()
