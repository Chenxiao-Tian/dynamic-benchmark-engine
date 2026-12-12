#!/usr/bin/env python3
"""Verify an ordinary package installation through its actual console script.

Install with this interpreter using ``python -m pip install --no-deps .`` first.
Both the installation and --out must be outside this source checkout. The output
directory must not exist; without --out, a new system temporary directory is
used and retained for inspection. No network calls or package installs occur.

The smoke runs catalog -> generate -> validate -> reference run from an empty
directory outside the checkout. Per-command logs and summary.json are retained
on success and failure. A graded CLI run can exit zero without passing, so its
recorded grade and completed attempt are checked explicitly.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


INSTALLATION_PROBE = r"""
from importlib import metadata
import json
from pathlib import Path
import sys
import sysconfig
import totem_bench
from totem_bench import cli

dist = metadata.distribution('totem-benchmark-engine')
files = {str(path).replace('\\', '/') for path in (dist.files or ())}
direct_url = json.loads(dist.read_text('direct_url.json') or '{}')
entries = [ep for ep in dist.entry_points
           if ep.group == 'console_scripts' and ep.name == 'totem-bench']
print(json.dumps({
    'python': sys.executable,
    'package_version': totem_bench.__version__,
    'distribution_version': dist.version,
    'package_origin': str(Path(totem_bench.__file__).resolve()),
    'cli_origin': str(Path(cli.__file__).resolve()),
    'recorded_package_origin': str(Path(dist.locate_file('totem_bench/__init__.py')).resolve()),
    'recorded_cli_origin': str(Path(dist.locate_file('totem_bench/cli.py')).resolve()),
    'has_package_records': {'totem_bench/__init__.py', 'totem_bench/cli.py'} <= files,
    'has_wheel_metadata': any(path.endswith('.dist-info/METADATA') for path in files),
    'editable': direct_url.get('dir_info', {}).get('editable', False),
    'entry_points': [ep.value for ep in entries],
    'entry_point_is_main': len(entries) == 1 and entries[0].load() is cli.main and callable(cli.main),
    'scripts_directory': sysconfig.get_path('scripts'),
}, ensure_ascii=False, indent=2))
"""


class SmokeFailure(Exception):
    """An installation or execution contract was not satisfied."""


def require(condition, message):
    if not condition:
        raise SmokeFailure(message)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def read_object(path):
    value = json.loads(path.read_text(encoding='utf-8'))
    require(isinstance(value, dict), f'Expected a JSON object: {path}')
    return value


def new_output(requested, checkout):
    if requested is None:
        parent = Path(tempfile.gettempdir()).resolve()
        require(not parent.is_relative_to(checkout),
                'System temporary directory is inside the checkout; supply an external --out.')
        return Path(tempfile.mkdtemp(prefix='totem-installed-smoke-', dir=parent)).resolve()
    requested = requested.expanduser().absolute()
    require(not requested.exists() and not requested.is_symlink(),
            f'Refusing to reuse an existing output path: {requested}')
    output = requested.resolve()
    require(not output.is_relative_to(checkout), '--out must be outside the source checkout.')
    output.mkdir(parents=True, exist_ok=False)
    return output


def run_json(name, argv, *, output, cwd, env, steps):
    """Preserve command diagnostics before interpreting its exit status or JSON."""
    log_base = output / 'logs' / name
    record = {'name': name, 'argv': [str(arg) for arg in argv], 'cwd': str(cwd),
              'stdout': str(log_base) + '.stdout.log',
              'stderr': str(log_base) + '.stderr.log', 'status': 'started'}
    steps.append(record)
    record_path = Path(str(log_base) + '.command.json')
    write_json(record_path, record)
    started = time.monotonic()
    stdout = stderr = ''
    try:
        proc = subprocess.run(record['argv'], cwd=cwd, env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace',
                              timeout=60, check=False)
        stdout, stderr = proc.stdout, proc.stderr
        record.update(status='finished', returncode=proc.returncode)
    except subprocess.TimeoutExpired as exc:
        def decoded(value):
            return value.decode('utf-8', errors='replace') if isinstance(value, bytes) else value or ''
        stdout, stderr = decoded(exc.stdout), decoded(exc.stderr)
        record.update(status='timeout', error='Command exceeded 60 seconds.')
        raise SmokeFailure(f'{name} timed out; inspect {record_path}') from exc
    except OSError as exc:
        record.update(status='launch_error', error=str(exc))
        raise SmokeFailure(f'{name} could not start: {exc}') from exc
    finally:
        record['elapsed_seconds'] = round(time.monotonic() - started, 6)
        Path(record['stdout']).write_text(stdout, encoding='utf-8')
        Path(record['stderr']).write_text(stderr, encoding='utf-8')
        write_json(record_path, record)
    require(proc.returncode == 0, f'{name} exited {proc.returncode}; inspect {record_path}')
    try:
        result = json.loads(stdout)
    except ValueError as exc:
        raise SmokeFailure(f'{name} did not emit valid JSON; inspect {record["stdout"]}') from exc
    require(isinstance(result, dict), f'{name} did not emit a JSON object.')
    return result


def verify(output, checkout, summary):
    cwd = output / 'cwd'
    cwd.mkdir()
    (output / 'logs').mkdir()
    env = dict(os.environ)
    for name in ('PYTHONPATH', 'PYTHONHOME'):
        env.pop(name, None)
    env.update(PYTHONNOUSERSITE='1', PYTHONSAFEPATH='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def command(name, argv):
        return run_json(name, argv, output=output, cwd=cwd, env=env, steps=summary['steps'])

    installation = command('00-installation', [sys.executable, '-I', '-B', '-c', INSTALLATION_PROBE])
    summary['installation'] = installation
    write_json(output / 'installation.json', installation)
    for name in ('package_origin', 'cli_origin'):
        origin = Path(installation[name]).resolve()
        require(not origin.is_relative_to(checkout), f'{name} resolves inside the source checkout: {origin}')
        require(origin == Path(installation['recorded_' + name]).resolve(),
                f'{name} does not match the installed distribution record.')
    require(installation['has_package_records'] and installation['has_wheel_metadata'],
            'Expected an installed wheel containing the package, not a source/editable distribution.')
    require(installation['editable'] is False, 'Editable installs are not accepted by this smoke.')
    require(installation['package_version'] == installation['distribution_version'],
            'Imported package version differs from installed distribution metadata.')
    require(installation['entry_points'] == ['totem_bench.cli:main'] and installation['entry_point_is_main'],
            'The installed totem-bench console entry point is missing or incorrect.')

    # Use this interpreter's installation scheme; an unactivated venv need not
    # put its scripts directory on PATH for this check to work.
    script_name = 'totem-bench.exe' if os.name == 'nt' else 'totem-bench'
    console = Path(installation['scripts_directory']) / script_name
    require(console.is_file(), f'Installed console script does not exist: {console}')
    summary['console_script'] = str(console)

    catalog = command('01-catalog', [console, 'catalog'])
    require(isinstance(catalog.get('components'), list) and catalog['components'], 'Catalog has no components.')
    require(isinstance(catalog.get('recipes'), list) and
            any(isinstance(recipe, dict) and recipe.get('id') == 'dinner.baseline'
                for recipe in catalog['recipes']), 'Catalog does not contain dinner.baseline.')

    generated_dir = output / 'generated'
    generated = command('02-generate', [console, 'generate', '--recipe-id', 'dinner.baseline',
                                       '--seed', '0', '--out', generated_dir])
    files = generated.get('files')
    require(isinstance(files, dict), 'Generate did not return a files object.')
    for name in ('public', 'evaluator'):
        require(isinstance(files.get(name), str), f'Generate did not return the {name} path.')
        path = Path(files[name]).resolve()
        require(path.is_relative_to(generated_dir) and path.is_file(),
                f'Generate returned a missing or unexpected {name} file: {path}')
    evaluator = Path(files['evaluator']).resolve()
    validation = command('03-validate', [console, 'validate', evaluator])
    require(validation.get('valid') is True and validation.get('errors') == [], 'Generated instance failed validation.')

    run_dir = output / 'run'
    result = command('04-run', [console, 'run', '--instance', evaluator, '--mode', 'reference',
                                '--run-kind', 'framework_verification', '--out', run_dir])
    recorded_run = read_object(run_dir / 'run.json')
    attempt = read_object(run_dir / 'attempt.json')
    require(isinstance(recorded_run.get('grade'), dict) and recorded_run['grade'].get('passed') is True,
            'Reference run did not pass its recorded grade.')
    require(isinstance(result.get('grade'), dict) and result['grade'].get('passed') is True,
            'Console result did not report a passing reference grade.')
    require(attempt.get('status') == result.get('status') == 'finished', 'Reference attempt did not finish.')
    require(bool(recorded_run.get('run_id')) and
            attempt.get('run_id') == result.get('run_id') == recorded_run['run_id'],
            'Attempt, console result, and recorded run IDs do not agree.')
    require(recorded_run.get('mode') == 'reference' and
            recorded_run.get('run_kind') == 'framework_verification', 'Unexpected run mode or attribution.')
    for name in ('benchmark.sqlite3', 'results.json', 'report.html'):
        require((run_dir / name).is_file(), f'Reference run did not produce {name}.')
    summary['checks'] = {'noneditable_install': True, 'origin_outside_checkout': True,
                         'console_entry_point': True, 'generated_instance_valid': True,
                         'reference_grade_passed': True, 'attempt_finished': True}
    summary['run_id'] = recorded_run['run_id']

    # A different provider must be present in the installed wheel and travel
    # through the same CLI, persistence and reporting path.
    expense_dir = output / 'expense-generated'
    expense = command('05-expense-generate', [console, 'generate', '--recipe-id', 'expense.baseline',
                                              '--seed', '0', '--out', expense_dir])
    expense_files = expense.get('files', {})
    for name in ('public', 'evaluator'):
        value = expense_files.get(name)
        require(isinstance(value, str), f'Expense generate did not return {name}.')
        path = Path(value).resolve()
        require(path.is_relative_to(expense_dir) and path.is_file(),
                f'Expense returned a missing or unexpected {name} file.')
    expense_validation = command('06-expense-validate', [console, 'validate', expense_files['evaluator']])
    require(expense_validation.get('valid') is True and expense_validation.get('errors') == [],
            'Installed expense provider failed validation.')
    expense_run_dir = output / 'expense-run'
    expense_result = command('07-expense-run', [console, 'run', '--instance', expense_files['evaluator'],
                                               '--mode', 'reference', '--out', expense_run_dir])
    expense_run = read_object(expense_run_dir / 'run.json')
    expense_attempt = read_object(expense_run_dir / 'attempt.json')
    require(expense_run.get('grade', {}).get('passed') is True and
            expense_result.get('grade', {}).get('passed') is True, 'Installed expense reference did not pass.')
    require(expense_attempt.get('status') == expense_result.get('status') == 'finished' and
            bool(expense_run.get('run_id')) and
            expense_attempt.get('run_id') == expense_result.get('run_id') == expense_run['run_id'],
            'Installed expense attempt and run disagree.')
    require(expense_run['grade']['score_profile'] != recorded_run['grade']['score_profile'],
            'Independent domains must retain distinct score profiles.')
    for name in ('benchmark.sqlite3', 'results.json', 'report.html'):
        require((expense_run_dir / name).is_file(), f'Expense run did not produce {name}.')
    summary['checks']['independent_expense_provider'] = True
    summary['expense_run_id'] = expense_run['run_id']

    # Package data and additive module entry points must also work away from
    # the checkout. This does not re-label the old single-snapshot runs.
    temporal = command('08-temporal-context', [sys.executable, '-I', '-B', '-m',
                         'totem_bench.temporal_eval', '--out-dir', output / 'temporal',
                         '--modes', 'reference'])
    reference = temporal.get('results', {}).get('reference', {})
    require(isinstance(temporal.get('authored_episodes'), int) and temporal['authored_episodes'] > 0,
            'Installed temporal package contains no authored fixtures.')
    require(reference.get('episode_passes') == reference.get('episode_count') == temporal['authored_episodes'],
            'Installed temporal reference did not pass every authored episode.')
    require(reference.get('checkpoint_passes') == reference.get('checkpoint_count') == temporal['checkpoints_per_candidate'],
            'Installed temporal reference did not pass every checkpoint.')
    probe = command('09-additive-entry-points', [sys.executable, '-I', '-B', '-c',
        "from importlib import metadata; import json; from pathlib import Path; "
        "from totem_bench import eval_diagnostics, temporal_eval, temporal_review, release_gate; "
        "from totem_bench.temporal_fixtures import load_fixtures; "
        "d=metadata.distribution('totem-benchmark-engine'); "
        "wanted={'totem-diagnostics':eval_diagnostics.main,'totem-temporal':temporal_eval.main,"
        "'totem-review':temporal_review.main,'totem-evidence-audit':release_gate.main}; "
        "eps={ep.name:ep for ep in d.entry_points if ep.group=='console_scripts' and ep.name in wanted}; "
        "print(json.dumps({'entries_valid':set(eps)==set(wanted) and all(eps[n].load() is f for n,f in wanted.items()), "
        "'diagnostics_origin':str(Path(eval_diagnostics.__file__).resolve()), "
        "'temporal_origin':str(Path(temporal_eval.__file__).resolve()), "
        "'review_origin':str(Path(temporal_review.__file__).resolve()), "
        "'audit_origin':str(Path(release_gate.__file__).resolve()), "
        "'first_episode_id':load_fixtures()['episodes'][0]['public_id']}))"])
    require(probe.get('entries_valid') is True, 'Installed additive console entry points are missing or incorrect.')
    require(all(not Path(probe[name]).is_relative_to(checkout)
                for name in ('diagnostics_origin', 'temporal_origin', 'review_origin', 'audit_origin')),
            'An additive module resolves inside the checkout.')
    summary['checks']['temporal_package_data_and_reference'] = True
    summary['checks']['additive_entry_points'] = True
    summary['temporal'] = temporal
    session = output / 'review-session-private'
    created = command('10-review-create', [sys.executable, '-I', '-B', '-m', 'totem_bench.temporal_review',
        'create', '--session', session, '--episode-id', probe['first_episode_id']])
    packet = command('11-review-first-packet', [sys.executable, '-I', '-B', '-m', 'totem_bench.temporal_review',
        'export', '--session', session, '--session-sha256', created['session_sha256'],
        '--checkpoint-index', '0', '--out', output / 'review-first-packet'])
    require(packet['checkpoint_index'] == 0 and created['independent_human_reviews'] == 0,
            'Installed reviewer handoff failed or claimed human evidence.')
    summary['checks']['installed_temporal_review_handoff'] = True
    # Generate a real diagnostic campaign using only the installed package.
    # Freeze its quality policy before calling candidates, then audit its saved
    # evidence through the installed module. No mock is called a product.
    audit_setup = r'''
from datetime import datetime, timezone
import json, sys
from pathlib import Path
from totem_bench.scenarios import compile_recipe, recipes, evaluation_policy
from totem_bench.cli import export_instance
from totem_bench.campaign import make_framework_config, run_campaign
from totem_bench.core import digest, write_json
from totem_bench.release_gate import sha
p=Path(sys.argv[1]); p.mkdir()
i=compile_recipe(next(r for r in recipes('dinner') if r['id']=='dinner.baseline'))
export_instance(i,p/'instances')
write_json(p/'suite.json',{'id':'installed-audit','version':'1.0.0','split':'development',
 'instance_ids':[i['id']],'evaluation':evaluation_policy([i])})
c=make_framework_config(p/'suite.json',p/'instances/evaluator',['native_calendar','reference','latest_message'])
policy={'schema_version':'1.0','scope':'engineering','policy_id':'installed-smoke-only',
 'frozen_at':datetime.now(timezone.utc).isoformat(),'campaign_config_sha256':digest(c),'suite_sha256':c['suite_sha256'],
 'target_arm':'B','min_public_worlds':1,'min_repetitions':1,'min_all_required_pass_rate':1.0,
 'max_ungraded_rate':0.0,'max_critical_failures':0,'max_p95_seconds':None,'max_total_cost_usd':None,
 'require_complete_usage':False}
write_json(p/'policy.json',policy)
run_campaign(c,p/'campaign')
print(json.dumps({'manifest_sha256':sha(p/'campaign/manifest.json')}))
'''
    evidence_root = output / 'audit-evidence'
    evidence = command('12-audit-source', [sys.executable, '-I', '-B', '-c', audit_setup, evidence_root])
    audited = command('13-evidence-audit', [sys.executable, '-I', '-B', '-m', 'totem_bench.release_gate',
        '--source', evidence_root / 'campaign', '--manifest-sha256', evidence['manifest_sha256'],
        '--policy', evidence_root / 'policy.json', '--out', output / 'audit-report.json'])
    require(audited['machine_checks_passed'] is True and audited['commercial_release_approved'] is False,
            'Installed evidence audit did not preserve its engineering boundary.')
    summary['checks']['installed_evidence_audit'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='New output directory outside the source checkout (default: a new temp directory)')
    args = parser.parse_args()
    checkout = Path(__file__).resolve().parents[1]
    summary = {'passed': False, 'started_at': datetime.now(timezone.utc).isoformat(),
               'source_checkout': str(checkout), 'python': sys.executable, 'steps': []}
    output = None
    started = time.monotonic()
    try:
        output = new_output(args.out, checkout)
        summary['output'] = str(output)
        write_json(output / 'summary.json', summary)
        verify(output, checkout, summary)
        summary['passed'] = True
    except Exception as exc:
        summary['error'] = {'type': type(exc).__name__, 'message': str(exc)}
    summary['elapsed_seconds'] = round(time.monotonic() - started, 6)
    if output is not None:
        write_json(output / 'summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2),
          file=sys.stdout if summary['passed'] else sys.stderr)
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
