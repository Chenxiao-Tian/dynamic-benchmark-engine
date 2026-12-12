"""Integration checks for the candidate boundary and runnable delivery."""
import contextlib
import io
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

from totem_bench.cli import export_instance, invoke_adapter, main
from totem_bench.generator import compile_recipe, recipes
from totem_bench.storage import Store


class CLIIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.instance = compile_recipe(next(r for r in recipes() if r['id'] == 'dinner.baseline'))

    def test_public_export_contains_only_visible_world_and_is_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_instance(self.instance, tmp)
            public = json.loads(Path(paths['public']).read_text())
            self.assertEqual(public, self.instance['world'])
            self.assertFalse({'gold', 'environment', 'recipe', 'manifest', 'seed'} & public.keys())
            self.assertNotIn('availability_date', json.dumps(public))
            self.assertEqual(json.loads(Path(paths['evaluator']).read_text()), self.instance)
            Path(paths['public']).write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Frozen export differs'):
                export_instance(self.instance, tmp)

    def test_stdio_adapter_receives_only_world_in_an_empty_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'inspect.py'
            script.write_text('import json,sys,os\nw=json.load(sys.stdin)\nprint(json.dumps({"keys":sorted(w),"cwd_files":os.listdir("."),"records":len(w["records"])}))\n')
            result = invoke_adapter(shlex.join([sys.executable, str(script)]), self.instance['world'])
            self.assertEqual(result['keys'], sorted(self.instance['world']))
            self.assertEqual(result['cwd_files'], [])
            self.assertEqual(result['records'], len(self.instance['world']['records']))

    def test_example_adapter_runs_through_full_cli_and_persistence(self):
        adapter = Path(__file__).resolve().parents[1] / 'examples' / 'adapter_stdio.py'
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_instance(self.instance, Path(tmp) / 'input')
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(['run', '--instance', paths['evaluator'], '--adapter-command',
                             shlex.join([sys.executable, str(adapter)]), '--out', str(Path(tmp)/'out')])
            self.assertEqual(code, 0)
            result = json.loads((Path(tmp)/'out'/'run.json').read_text())
            self.assertTrue(result['grade']['passed'])
            self.assertEqual(result['mode'], 'external_adapter')
            self.assertEqual(result['run_kind'], 'framework_verification')
            with Store(Path(tmp)/'out'/'benchmark.sqlite3') as store:
                self.assertEqual(store.summary()['runs'], 1)
                self.assertEqual(store.get_run(result['id']), result)

    def test_builtin_reference_cannot_be_labelled_real_totem(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_instance(self.instance, tmp)
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                code = main(['run', '--instance', paths['evaluator'], '--run-kind', 'real_totem'])
            self.assertEqual(code, 2)
            self.assertIn('requires an actual external context or adapter', error.getvalue())

    def test_malformed_adapter_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'bad.py'
            script.write_text('print("not json")\n')
            with self.assertRaisesRegex(ValueError, 'one JSON context object'):
                invoke_adapter(shlex.join([sys.executable, str(script)]), self.instance['world'])


if __name__ == '__main__':
    unittest.main()
