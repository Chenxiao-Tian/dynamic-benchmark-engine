"""Regression acceptance for external inputs, complete attempts and comparison scopes."""
import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

from totem_bench.cli import (InvalidContextError, _evaluation_policy, _summarize,
                             evaluate_instance, export_instance, main)
from totem_bench.context import build_context
from totem_bench.generator import compile_recipe, recipes
from totem_bench.storage import Store


class RevisedCLI(unittest.TestCase):
    def setUp(self):
        self.instance = compile_recipe(next(r for r in recipes() if r['id'] == 'dinner.baseline'))

    def cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_null_is_not_an_omitted_context(self):
        with patch('totem_bench.context.build_context', side_effect=AssertionError('must not substitute reference')):
            with self.assertRaises(InvalidContextError):
                evaluate_instance(self.instance, context=None)
        self.assertTrue(evaluate_instance(self.instance)[2]['passed'])

    def test_invalid_external_files_are_recorded_without_grade(self):
        for text in ['null', '[]', '{}', '{"value":NaN}', '{"date":1,"date":2}', 'not json']:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(self.instance, base / 'input')
                f = base / 'context.json'
                f.write_text(text)
                out = base / 'out'
                code, _, stderr = self.cli(['run', '--instance', paths['evaluator'], '--context', str(f),
                    '--run-kind', 'real_totem', '--out', str(out)])
                self.assertEqual(code, 2, stderr)
                attempt = json.loads((out / 'attempt.json').read_text())
                self.assertEqual(attempt['status'], 'invalid_output')
                self.assertIsNone(attempt['run_id'])
                self.assertFalse((out / 'run.json').exists())
                with Store(out / 'benchmark.sqlite3') as store:
                    self.assertEqual(len(store.list_attempts()), 1)
                    self.assertEqual(store.list_runs(), [])
                report = json.loads((out / 'results.json').read_text())
                self.assertEqual(report['summary']['attempts']['total'], 1)
                self.assertEqual(report['summary']['runs'], 0)

    def test_adapter_failures_keep_the_attempt_denominator(self):
        cases = [('bad_json', 'print("not json")', 'invalid_output', '2'),
                 ('exit', 'raise SystemExit(1)', 'adapter_error', '2'),
                 ('timeout', 'import time; time.sleep(0.3)', 'adapter_timeout', '0.03')]
        for name, body, expected, timeout in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                paths = export_instance(self.instance, base / 'input')
                adapter = base / 'adapter.py'
                adapter.write_text(body + '\n')
                out = base / 'out'
                code, _, stderr = self.cli(['run', '--instance', paths['evaluator'], '--adapter-command',
                    shlex.join([sys.executable, str(adapter)]), '--adapter-timeout', timeout, '--out', str(out)])
                self.assertEqual(code, 2, stderr)
                with Store(out / 'benchmark.sqlite3') as store:
                    attempts = store.list_attempts()
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(attempts[0]['status'], expected)
                    self.assertEqual(store.list_runs(), [])

    def test_attempt_is_committed_before_candidate_invocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            paths = export_instance(self.instance, base / 'input')
            out = base / 'out'

            def candidate(command, world, timeout):
                with Store(out / 'benchmark.sqlite3') as second_connection:
                    attempts = second_connection.list_attempts()
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(attempts[0]['status'], 'started')
                return build_context(world)

            with patch('totem_bench.cli.invoke_adapter', side_effect=candidate):
                code, _, err = self.cli(['run', '--instance', paths['evaluator'], '--adapter-command',
                                         'test-adapter', '--out', str(out)])
            self.assertEqual(code, 0, err)
            with Store(out / 'benchmark.sqlite3') as store:
                attempt = store.list_attempts()[0]
                run = store.get_run(attempt['run_id'])
                self.assertEqual(attempt['status'], 'finished')
                self.assertEqual(attempt['config'], run['config'])

    def test_hidden_variant_public_filenames_are_identical(self):
        other = compile_recipe(next(r for r in recipes() if r['id'] == 'dinner.availability_flip'))
        with tempfile.TemporaryDirectory() as tmp:
            left = export_instance(self.instance, tmp)
            right = export_instance(other, tmp)
            self.assertEqual(left['public'], right['public'])
            self.assertTrue(Path(left['public']).name.startswith('TASK-'))
            self.assertNotEqual(left['evaluator'], right['evaluator'])

    def test_mixed_evaluators_profiles_and_run_kinds_cannot_be_averaged(self):
        c, e, grade = evaluate_instance(self.instance)
        run = {'mode': 'reference', 'run_kind': 'framework_verification', 'grade': grade}
        for target, key, value in [('grade', 'evaluator_version', '9.0.0'),
                                   ('grade', 'score_profile', 'other-profile'),
                                   ('run', 'run_kind', 'real_totem')]:
            with self.subTest(key=key):
                other = deepcopy(run)
                (other['grade'] if target == 'grade' else other)[key] = value
                with self.assertRaisesRegex(ValueError, 'Cannot aggregate mixed'):
                    _summarize([run, other])

    def test_suite_continues_after_candidate_failure_and_keeps_both_attempts(self):
        meeting = compile_recipe(next(r for r in recipes() if r['id'] == 'meeting.baseline'))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for instance in [meeting, self.instance]:
                export_instance(instance, base / 'input')
            suite = {'id': 'regression-suite', 'version': '1.1.0',
                     'instance_ids': [meeting['id'], self.instance['id']], 'evaluation': _evaluation_policy()}
            sf = base / 'suite.json'
            sf.write_text(json.dumps(suite))
            out = base / 'out'

            def candidate(command, world, timeout):
                from totem_bench.cli import AdapterError
                if any('海棠' in str(r['payload']) for r in world['records']):
                    raise AdapterError('intentional fixture failure')
                return build_context(world)

            with patch('totem_bench.cli.invoke_adapter', side_effect=candidate):
                code, _, _ = self.cli(['run-suite', '--suite', str(sf), '--instances', str(base / 'input/evaluator'),
                    '--adapter-command', 'test-adapter', '--out', str(out)])
            self.assertEqual(code, 2)
            report = json.loads((out / 'results.json').read_text())
            self.assertEqual(report['summary']['attempts']['statuses'], {'adapter_error': 1, 'finished': 1})
            self.assertEqual(report['summary']['runs'], 1)
            self.assertTrue(report['runs'][0]['grade']['passed'])
            with Store(out / 'benchmark.sqlite3') as store:
                self.assertEqual(len(store.list_attempts(suite['id'], suite['version'])), 2)
                self.assertEqual(len(store.list_runs(suite['id'], suite['version'])), 1)

    def test_campaign_output_reuse_is_rejected_without_overwriting_old_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            paths = export_instance(self.instance, base / 'input')
            argv = ['run', '--instance', paths['evaluator'], '--out', str(base / 'out')]
            self.assertEqual(self.cli(argv)[0], 0)
            before = (base / 'out/run.json').read_bytes()
            code, _, err = self.cli(argv)
            self.assertEqual(code, 2)
            self.assertIn('choose a new --out', err)
            self.assertEqual((base / 'out/run.json').read_bytes(), before)

    def test_legacy_replay_is_explicit_and_cannot_be_real_totem(self):
        legacy = Path(__file__).parent / 'fixtures/legacy_v1_dinner_baseline.json'
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = self.cli(['run', '--instance', str(legacy), '--out', str(Path(tmp) / 'blocked')])
            self.assertEqual(code, 2)
            self.assertIn('not blind-safe', err)
            code, _, err = self.cli(['run', '--instance', str(legacy), '--allow-legacy-replay', '--out', str(Path(tmp) / 'historical')])
            self.assertEqual(code, 0, err)
            result = json.loads((Path(tmp) / 'historical/summary.json').read_text())
            self.assertFalse(result['blind_safe'])
            code, _, err = self.cli(['run', '--instance', str(legacy), '--allow-legacy-replay',
                '--adapter-command', 'test-adapter', '--run-kind', 'real_totem', '--out', str(Path(tmp) / 'real')])
            self.assertEqual(code, 2)
            self.assertIn('restricted to framework_verification', err)


if __name__ == '__main__':
    unittest.main()
