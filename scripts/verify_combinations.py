#!/usr/bin/env python3
"""Exhaustive fixed-order module-subset check for the two current templates.

Standard library only. Can run from any working directory:
  python3 /path/to/engine/scripts/verify_combinations.py --out /path/to/combinations.json

This covers catalog-order subsets, seed=0 and parameters={}. It does not cover
all permutations, parameters, open text, real adapters or independent domains.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

sys.dont_write_bytecode = True
ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from totem_bench import __version__
from totem_bench.context import build_context
from totem_bench.generator import GENERATOR_VERSION, RECIPE_VERSION, catalog, compile_recipe, public_world, recipes
from totem_bench.grading import EVALUATOR_VERSION, SCORE_PROFILE, grade
from totem_bench.runtime import execute


def declared_errors(modules, contracts):
    """Check public catalog declarations separately from generator acceptance.

    Both current base templates supply every primitive prerequisite. Component
    prerequisites, unlike those primitives, must appear earlier in the subset.
    This independent check ensures a compiler failure on a declared-valid
    recipe cannot be counted as an ordinary rejected combination.
    """
    component_ids = {item['id'] for item in contracts}
    provided = {p for item in contracts for p in item['prerequisites']} - component_ids
    registry = {item['id']: item for item in contracts}
    errors = []
    for name in modules:
        item = registry[name]
        missing = set(item['prerequisites']) - provided
        conflicts = set(item['conflicts']) & set(modules)
        if missing:
            errors.append({'kind': 'missing_prerequisite', 'module': name, 'requires': sorted(missing)})
        if conflicts:
            errors.append({'kind': 'conflicting_components', 'module': name, 'conflicts': sorted(conflicts)})
        provided.add(name)
    return errors


def verify():
    start = time.perf_counter()
    contracts = catalog()
    module_ids = [item['id'] for item in contracts]
    scenarios = ('dinner', 'meeting')
    counts = Counter(attempts=0, declared_valid=0, declared_invalid=0, rejected=0,
                     compiled=0, evaluated=0, passed=0)
    rejections = Counter()
    failures = []
    for scenario in scenarios:
        for mask in range(1 << len(module_ids)):
            modules = [name for index, name in enumerate(module_ids) if mask & (1 << index)]
            recipe = {'id': f'verification.{scenario}.{mask}', 'version': RECIPE_VERSION,
                      'scenario': scenario, 'modules': modules, 'parameters': {}}
            declared = declared_errors(modules, contracts)
            counts['attempts'] += 1
            counts['declared_invalid' if declared else 'declared_valid'] += 1
            try:
                instance = compile_recipe(recipe, seed=0)
            except Exception as exc:
                if declared and isinstance(exc, ValueError):
                    counts['rejected'] += 1
                    rejections['+'.join(sorted({e['kind'] for e in declared}))] += 1
                else:
                    failures.append({'phase': 'compile', 'recipe': recipe,
                                     'declared_errors': declared,
                                     'error_type': type(exc).__name__, 'error': str(exc)})
                continue
            if declared:
                failures.append({'phase': 'accepted_invalid_recipe', 'recipe': recipe,
                                 'declared_errors': declared, 'instance_id': instance['id']})
                continue
            counts['compiled'] += 1
            before = deepcopy(instance)
            try:
                context = build_context(public_world(instance))
                execution = execute(instance['world'], context, instance['environment'])
                result = grade(instance, context, execution)
                counts['evaluated'] += 1
                if not result['passed'] or instance != before:
                    failures.append({
                        'phase': 'evaluation', 'recipe': recipe, 'instance_id': instance['id'],
                        'instance_unchanged': instance == before,
                        'expected_outcome': instance['gold']['outcome'],
                        'actual_outcome': execution.get('outcome'),
                        'context_score': result['context_score'], 'task_score': result['task_score'],
                        'passed': result['passed'], 'critical_failures': result.get('critical_failures', []),
                        'failed_checks': [c for c in result['checks'] if c.get('applicable', True) and not c['passed']],
                        'context': context,
                    })
                else:
                    counts['passed'] += 1
            except Exception as exc:
                failures.append({'phase': 'evaluation_exception', 'recipe': recipe,
                                 'instance_id': instance['id'],
                                 'error_type': type(exc).__name__, 'error': str(exc)})

    builtins = {r['id']: r for r in recipes()}
    hidden_checks = []
    for scenario in scenarios:
        baseline = compile_recipe(builtins[scenario + '.baseline'], seed=0)
        for variant in ('availability_flip', 'no_slots', 'booking_failure', 'race_loss'):
            other = compile_recipe(builtins[scenario + '.' + variant], seed=0)
            check = {'scenario': scenario, 'variant': variant, 'seed': 0,
                     'same_public_world': public_world(baseline) == public_world(other),
                     'different_private_instance': baseline['id'] != other['id']}
            hidden_checks.append(check)
            if not check['same_public_world'] or not check['different_private_instance']:
                failures.append({'phase': 'public_counterfactual_boundary', 'recipe': other['recipe'], **check})

    return {
        'engine_version': __version__, 'generator_version': GENERATOR_VERSION,
        'evaluator_version': EVALUATOR_VERSION, 'score_profile': SCORE_PROFILE,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': {'scenarios': list(scenarios), 'seed': 0, 'parameters': {},
                  'module_order': module_ids, 'enumeration': 'all catalog-order component subsets',
                  'excluded': ['other module permutations', 'other parameters/seeds', 'open text',
                               'real Totem/adapters', 'independent business domains'],
                  'interpretation': 'Internal consistency and public-boundary verification; not a product performance benchmark.'},
        'counts': dict(counts), 'rejection_categories': dict(rejections),
        'hidden_counterfactual_checks': hidden_checks,
        'failures': failures, 'passed': not failures,
        'elapsed_seconds': round(time.perf_counter() - start, 6),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path, help='Output JSON file')
    args = parser.parse_args()
    result = verify()
    output = args.out.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(output), 'counts': result['counts'],
                      'failures': len(result['failures']), 'passed': result['passed'],
                      'elapsed_seconds': result['elapsed_seconds']}, ensure_ascii=False, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
