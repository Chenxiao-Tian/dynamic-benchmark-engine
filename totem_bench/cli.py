"""Runnable command-line interface for composition, exports and recorded evaluation."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone

from . import __version__
from .core import canonical_json, digest, read_json, write_json
from .process_io import run_bounded

_MISSING = object()
CONTROLLER_VERSION = "fixed-controller-v1"


class InvalidContextError(ValueError):
    status = "invalid_output"


class AdapterError(ValueError):
    status = "adapter_error"


class AdapterTimeout(AdapterError):
    status = "adapter_timeout"


def _strict_json(text):
    def invalid_constant(value):
        raise ValueError(f"Non-finite JSON number: {value}")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON object key: {key}")
            result[key] = value
        return result

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("JSON floating-point value exceeds the finite range")
        return result

    try:
        result = json.loads(text, parse_constant=invalid_constant, parse_float=finite_float,
                            object_pairs_hook=unique_object)
    except RecursionError:
        raise ValueError("JSON nesting exceeds the supported depth") from None
    pending = [(result, 0)]
    while pending:
        value, depth = pending.pop()
        if depth > 128:
            raise ValueError("JSON nesting exceeds the supported depth")
        if isinstance(value, dict):
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
    return result


def _read_context(path):
    try:
        raw = Path(path).read_bytes()
        if len(raw) > 2_000_000:
            raise ValueError("Context exceeds 2 MB")
        return _strict_json(raw.decode("utf-8"))
    except (ValueError, OSError, UnicodeError) as exc:
        raise InvalidContextError(f"Invalid external Context file: {exc}") from exc


def export_instance(instance, out, *, allow_legacy=False):
    """The public file is a narrow world-only export. The maintainer file has answers."""
    from .scenarios import public_world
    world = public_world(instance, allow_legacy=allow_legacy)
    out = Path(out)
    private = out / "evaluator"
    private.mkdir(parents=True, exist_ok=True)
    try:
        private.chmod(0o700)
    except OSError:
        pass
    for folder, value, key in [("public", world, world["task_id"]), ("evaluator", instance, instance["id"])]:
        path = out / folder / (key + ".json")
        if path.exists() and read_json(path) != value:
            raise ValueError(f"Frozen export differs: {path}; use a new version/output directory")
        write_json(path, value)
        if folder == "evaluator":
            try:
                path.chmod(0o600)
            except OSError:
                pass
    return {"public": str(out / "public" / (world["task_id"] + ".json")),
            "evaluator": str(private / (instance["id"] + ".json"))}


def invoke_adapter(command, world, timeout=30):
    """JSON stdio contract. This is data minimization, NOT a hostile-code sandbox."""
    if not isinstance(command, str):
        raise AdapterError("Adapter command must be a string")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise AdapterError(f"Invalid adapter command: {exc}") from exc
    if not argv:
        raise AdapterError("Empty adapter command")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Adapter timeout must be finite and positive")
    safe_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "LC_ALL") if k in os.environ}
    safe_env["PYTHONIOENCODING"] = "utf-8"
    try:
        with tempfile.TemporaryDirectory(prefix="totem-adapter-") as cwd:
            proc = run_bounded(argv, canonical_json(world).encode("utf-8"), timeout=timeout,
                               cwd=cwd, env=safe_env)
    except (OSError, UnicodeError):
        raise AdapterError("Adapter invocation failed; verify command and POSIX execution host") from None
    if proc.reason == "timeout":
        raise AdapterTimeout(f"Adapter timed out after {timeout} seconds")
    if proc.reason == "stdout_limit":
        raise InvalidContextError("Adapter output exceeds 2 MB")
    if proc.reason == "stderr_limit":
        raise AdapterError("Adapter stderr exceeds 2 MB")
    if proc.returncode:
        raise AdapterError(f"Adapter exited with status {proc.returncode}")
    try:
        context = _strict_json(proc.stdout.decode("utf-8"))
    except UnicodeError:
        # Preserve the legacy CLI's transport/encoding failure classification.
        raise AdapterError("Adapter stdout is not valid UTF-8") from None
    except ValueError as exc:
        raise InvalidContextError("Adapter stdout must be one JSON context object") from exc
    if not isinstance(context, dict):
        raise InvalidContextError("Adapter output must be an object")
    return context


def evaluate_instance(instance, mode="reference", context=_MISSING, adapter_command=None, timeout=30, *, allow_legacy=False):
    from .scenarios import scenario_for_instance
    from copy import deepcopy
    scenario = scenario_for_instance(instance)
    world = scenario.public_world(instance, allow_legacy=allow_legacy)
    before = digest(instance)
    if adapter_command is not None:
        if context is not _MISSING:
            raise ValueError("Provide only one external Context source")
        context = invoke_adapter(adapter_command, deepcopy(world), timeout)
    elif context is _MISSING:
        context = scenario.build_context(deepcopy(world), mode)
    errors = scenario.validate_context(context)
    if errors:
        raise InvalidContextError("Invalid Context schema: " + "; ".join(errors))
    execution = scenario.execute(deepcopy(world), deepcopy(context), deepcopy(instance["environment"]))
    result = scenario.grade(instance, context, execution)
    if digest(instance) != before:
        raise AssertionError("Evaluation mutated the frozen instance")
    return context, execution, result


def _summarize(runs, evaluator_version=None):
    """Reject mixed comparison policies instead of silently averaging them."""
    policies = {(r["grade"]["evaluator_version"], r["grade"].get("score_profile"), r["run_kind"],
                 r.get("config", {}).get("controller")) for r in runs}
    if len(policies) > 1:
        raise ValueError("Cannot aggregate mixed evaluator versions, score profiles, run kinds or controllers")
    if evaluator_version is not None and any(p[0] != evaluator_version for p in policies):
        raise ValueError("Run grades do not match the requested evaluator_version")
    modes = {}
    for run in runs:
        mode = run["mode"]
        g = run["grade"]
        entry = modes.setdefault(mode, {"runs": 0, "context_passes": 0, "task_passes": 0,
                                      "mean_context_score": 0, "mean_task_score": 0,
                                      "business_outcomes": {}, "critical_failures": 0,
                                      "evaluator_version": g["evaluator_version"], "score_profile": g.get("score_profile"),
                                      "run_kind": run["run_kind"]})
        entry["runs"] += 1
        entry["context_passes"] += bool(g["context_pass"])
        entry["task_passes"] += bool(g["task_pass"])
        entry["mean_context_score"] += g["context_score"]
        entry["mean_task_score"] += g["task_score"]
        entry["critical_failures"] += len(g.get("critical_failures", []))
        outcome = str(g["business_outcome"])
        entry["business_outcomes"][outcome] = entry["business_outcomes"].get(outcome, 0) + 1
    for entry in modes.values():
        for key in ("mean_context_score", "mean_task_score"):
            entry[key] = round(entry[key] / entry["runs"], 3)
    return modes


def _evaluation_policy(instance=None):
    from .scenarios import get_scenario, scenario_for_instance
    scenario = get_scenario("dinner") if instance is None else scenario_for_instance(instance)
    return scenario.evaluation_policy()


def _source_mode(args):
    return "external_context" if getattr(args, "context", None) is not None else "external_adapter" if args.adapter_command is not None else args.mode


def _run_config(args, instance, run_group_id, suite=None):
    config = {"engine_version": __version__, **_evaluation_policy(instance),
              "run_group_id": run_group_id, "context_source": _source_mode(args),
              "public_sha256": instance["manifest"]["public_sha256"],
              "adapter_command_sha256": digest(args.adapter_command) if args.adapter_command is not None else None,
              "system_id": getattr(args, "system_id", None) or "unspecified",
              "system_version": getattr(args, "system_version", None) or "unspecified"}
    if suite is not None:
        config.update(suite_id=suite["id"], suite_version=suite["version"])
    return config


def _record_attempt(store, instance, args, config):
    """Persist before calling the candidate; failure has a status, never a grade."""
    mode = _source_mode(args)
    attempt_id = store.begin_attempt(instance["id"], mode, run_kind=args.run_kind, config=config)
    try:
        supplied = _read_context(args.context) if getattr(args, "context", None) is not None else _MISSING
        context, execution, result = evaluate_instance(
            instance, args.mode, context=supplied, adapter_command=args.adapter_command,
            timeout=args.adapter_timeout, allow_legacy=getattr(args, "allow_legacy_replay", False))
        run_id = store.commit_run(instance["id"], mode, context, execution, result,
                                  config=config, run_kind=args.run_kind)
        store.finish_attempt(attempt_id, "finished", run_id=run_id)
        run = store.get_run(run_id)
    except Exception as exc:
        status = getattr(exc, "status", "runner_error")
        store.finish_attempt(attempt_id, status, error={"type": type(exc).__name__, "message": str(exc)[:2000]})
        run = None
    return store.get_attempt(attempt_id), run


def _attempt_summary(attempts, runs):
    statuses = {}
    by_mode = {}
    for attempt in attempts:
        status = attempt["status"]
        statuses[status] = statuses.get(status, 0) + 1
        entry = by_mode.setdefault(attempt["mode"], {"attempts": 0, "statuses": {}})
        entry["attempts"] += 1
        entry["statuses"][status] = entry["statuses"].get(status, 0) + 1
    return {"total": len(attempts), "statuses": statuses, "by_mode": by_mode,
            "graded_runs": len(runs), "passed_graded_runs": sum(bool(r["grade"]["passed"]) for r in runs),
            "note": "Scores describe graded runs only. All attempts, including candidate errors, infrastructure errors and unfinished attempts, remain in the ledger."}


def _write_campaign(out, instances, runs, attempts, suite, storage_summary, *, stages=None):
    from .scenarios import catalog, evaluation_policy, get_scenario, is_blind_safe
    from .report import render_report
    policy = evaluation_policy(instances)
    modes = _summarize(runs, evaluator_version=policy["evaluator_version"])
    kinds = sorted({a["run_kind"] for a in attempts})
    scenario_ids = sorted({i["recipe"]["scenario"] for i in instances})
    components = {}
    for scenario_id in scenario_ids:
        for component in catalog(scenario_id):
            components[(component["id"], component["version"])] = component
    summary = {"engine_version": __version__, "evaluation": policy,
               "execution_type": "external_system_evaluation" if any(r["mode"].startswith("external_") for r in runs) or any(a["mode"].startswith("external_") for a in attempts) else "deterministic_framework_verification",
               "real_totem_runs": sum(r["run_kind"] == "real_totem" for r in runs),
               "run_kinds": kinds, "scenarios": scenario_ids,
               "scenario_definitions": [get_scenario(s).describe() for s in scenario_ids],
               "recipes": len({(i["recipe"]["id"], i["recipe"]["version"]) for i in instances}),
               "components": len(components), "instances": len(instances),
               "public_worlds": len({i["world"]["task_id"] for i in instances}),
               "blind_safe": all(is_blind_safe(i) for i in instances),
               "runs": len(runs), "attempts": _attempt_summary(attempts, runs),
               "suite": suite, "modes": modes, "stages": stages or {}, "storage": storage_summary}
    report = {"audience": "maintainer", "generated_at": datetime.now(timezone.utc).isoformat(),
              "summary": summary, "components": list(components.values()), "instances": instances, "runs": runs, "attempts": attempts}
    write_json(out / "suite.json", suite)
    write_json(out / "summary.json", summary)
    write_json(out / "results.json", report)
    render_report(report, out / "report.html")
    return report


def _validate_run_request(args, instances):
    from .scenarios import validate_instance, is_blind_safe, scenario_for_instance
    if args.run_kind == "real_totem" and not (getattr(args, "context", None) is not None or args.adapter_command is not None):
        raise ValueError("real_totem requires an actual external context or adapter; built-ins are framework verification")
    if not math.isfinite(args.adapter_timeout) or args.adapter_timeout <= 0:
        raise ValueError("Adapter timeout must be finite and positive")
    if getattr(args, "allow_legacy_replay", False) and args.run_kind != "framework_verification":
        raise ValueError("Legacy replay is restricted to framework_verification")
    for instance in instances:
        errors = validate_instance(instance)
        if errors:
            raise ValueError("Invalid instance: " + "; ".join(errors))
        if not is_blind_safe(instance) and not getattr(args, "allow_legacy_replay", False):
            raise ValueError("Legacy instance is not blind-safe; use --allow-legacy-replay for historical framework verification")
        if getattr(args, "context", None) is None and args.adapter_command is None:
            scenario = scenario_for_instance(instance)
            if args.mode not in scenario.modes:
                raise ValueError(f"Mode {args.mode!r} is not supported by scenario {scenario.id!r}")


def _prepare_output(path):
    out = Path(path).resolve()
    if any((out / name).exists() for name in ("benchmark.sqlite3", "results.json", "run.json", "attempt.json")):
        raise ValueError("Output already contains a campaign; choose a new --out directory")
    out.mkdir(parents=True, exist_ok=True)
    return out


def run_one(args):
    from .storage import Store
    from .scenarios import catalog
    instance = read_json(args.instance)
    _validate_run_request(args, [instance])
    out = _prepare_output(args.out)
    group = "TDG-" + uuid.uuid4().hex
    suite = {"id": "totem-single", "version": __version__ + "-" + digest(instance["id"])[:10],
             "instance_ids": [instance["id"]], "split": "development", "evaluation": _evaluation_policy(instance)}
    with Store(out / "benchmark.sqlite3") as store:
        store.register_components(catalog(instance["recipe"]["scenario"]))
        store.put_instance(instance)
        store.put_suite(suite)
        attempt, run = _record_attempt(store, instance, args, _run_config(args, instance, group, suite))
        summary = store.summary()
    write_json(out / "attempt.json", attempt)
    if run:
        write_json(out / "run.json", run)
    _write_campaign(out, [instance], [run] if run else [], [attempt], suite, summary)
    result = {"attempt_id": attempt["attempt_id"], "status": attempt["status"],
              "run_id": run["run_id"] if run else None, "grade": run["grade"] if run else None,
              "attempt": str(out / "attempt.json"), "report": str(out / "report.html")}
    if not run:
        result["error"] = attempt["error"]
    print(json.dumps(result, ensure_ascii=False, indent=2), file=sys.stdout if run else sys.stderr)
    return 0 if run else 2


def run_suite(args):
    from .scenarios import catalog, evaluation_policy
    from .storage import Store
    suite = read_json(args.suite)
    ids = suite.get("instance_ids")
    if not isinstance(ids, list) or not ids or len(set(ids)) != len(ids):
        raise ValueError("Suite requires unique nonempty instance_ids")
    root = Path(args.instances).resolve()
    instances = []
    for iid in ids:
        if not isinstance(iid, str) or len(iid) != 28 or not iid.startswith("TDI-") or any(c not in "0123456789abcdef" for c in iid[4:]):
            raise ValueError("Invalid instance id in suite")
        instance = read_json(root / (iid + ".json"))
        if instance.get("id") != iid:
            raise ValueError("Instance file does not match frozen suite membership")
        instances.append(instance)
    _validate_run_request(args, instances)
    if suite.get("evaluation") != evaluation_policy(instances):
        raise ValueError("Suite must explicitly pin the selected scenarios' evaluator, score profile and controller")
    out = _prepare_output(args.out)
    group = "TDG-" + uuid.uuid4().hex
    runs, attempts = [], []
    with Store(out / "benchmark.sqlite3") as store:
        for scenario_id in {i["recipe"]["scenario"] for i in instances}:
            store.register_components(catalog(scenario_id))
        for instance in instances:
            store.put_instance(instance)
        store.put_suite(suite)
        for instance in instances:
            attempt, run = _record_attempt(store, instance, args, _run_config(args, instance, group, suite))
            attempts.append(attempt)
            if run is not None:
                runs.append(run)
        summary = store.summary()
    report = _write_campaign(out, instances, runs, attempts, suite, summary)
    print(json.dumps({"out": str(out), "run_group_id": group, "summary": report["summary"]}, ensure_ascii=False, indent=2))
    return 0 if len(runs) == len(attempts) else 2


def demo(args):
    from .scenarios import catalog, recipes, compile_recipe, evaluation_policy, select_scenarios
    from .storage import Store
    seeds = [int(v) for v in args.seeds.split(",")]
    selector = getattr(args, "scenario", "rescheduling")
    specs = select_scenarios(selector)
    defaults = specs[0].modes
    modes = [v.strip() for v in (args.modes or ",".join(defaults)).split(",") if v.strip()]
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Seeds must be a nonempty list of unique integers")
    if not modes or len(set(modes)) != len(modes):
        raise ValueError("Modes must be a nonempty list without duplicates")
    if any(v not in spec.modes for v in modes for spec in specs):
        raise ValueError("Unknown diagnostic mode")
    stages = {}
    start = time.perf_counter()
    instances = [compile_recipe(recipe, seed) for recipe in recipes(selector) for seed in seeds]
    policy = evaluation_policy(instances)
    out = _prepare_output(args.out)
    stages["compile_and_validate_seconds"] = round(time.perf_counter() - start, 6)
    suite = {"id": "totem-dynamic-development" if selector == "rescheduling" else f"totem-{selector}-development", "version": __version__ + "-" + digest({"ids": [i["id"] for i in instances], "evaluation": policy})[:10],
             "split": "development", "kind": "synthetic_development", "seeds": seeds,
             "evaluation": policy,
             "instance_ids": [i["id"] for i in instances], "scenarios": sorted({i["recipe"]["scenario"] for i in instances}),
             "note": "Controlled synthetic fixture verification. Not a held-out Totem performance benchmark."}
    runs, attempts = [], []
    group = "TDG-" + uuid.uuid4().hex
    start = time.perf_counter()
    with Store(out / "benchmark.sqlite3") as store:
        store.register_components(catalog(selector))
        for instance in instances:
            store.put_instance(instance)
            export_instance(instance, out / "instances")
        store.put_suite(suite)
        for instance in instances:
            for mode in modes:
                options = argparse.Namespace(mode=mode, context=None, adapter_command=None,
                    adapter_timeout=30, run_kind="framework_verification", allow_legacy_replay=False,
                    system_id=mode, system_version=__version__)
                config = {**_run_config(options, instance, group, suite), "deterministic": True}
                attempt, run = _record_attempt(store, instance, options, config)
                attempts.append(attempt)
                if run is not None:
                    runs.append(run)
        storage_summary = store.summary()
    stages["run_grade_and_persist_seconds"] = round(time.perf_counter() - start, 6)
    report = _write_campaign(out, instances, runs, attempts, suite, storage_summary, stages=stages)
    print(json.dumps({"out":str(out),"run_group_id":group,"summary":report["summary"]},ensure_ascii=False,indent=2))
    return 0 if len(runs) == len(attempts) else 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="totem-bench", description="Totem 动态组合评测框架")
    sub = parser.add_subparsers(dest="command", required=True)
    catalogp = sub.add_parser("catalog", help="打印模块目录与内置配方")
    catalogp.add_argument("--scenario", default="all", help="场景或业务域；默认 all")
    sub.add_parser("scenarios", help="查看已注册场景、输入模式与独立评分策略")
    generate = sub.add_parser("generate", help="根据配方生成和冻结实例")
    choose = generate.add_mutually_exclusive_group(required=True)
    choose.add_argument("--recipe", help="JSON recipe file")
    choose.add_argument("--recipe-id", help="built-in recipe ID")
    generate.add_argument("--seed", type=int, default=0)
    generate.add_argument("--out", default="local-runs/generated")
    validate = sub.add_parser("validate", help="校验完整评测实例及其摘要")
    validate.add_argument("instance")
    run = sub.add_parser("run", help="对单实例执行参考实现或接入一个Context输出")
    run.add_argument("--instance", required=True)
    source = run.add_mutually_exclusive_group()
    source.add_argument("--mode", default="reference", help="所选场景支持的参考或诊断模式")
    source.add_argument("--context", help="JSON Context from the system under test")
    source.add_argument("--adapter-command", help="Trusted executable: JSON world on stdin, JSON Context on stdout; no shell")
    run.add_argument("--adapter-timeout", type=float, default=30)
    run.add_argument("--run-kind", choices=["framework_verification","real_totem"], default="framework_verification")
    run.add_argument("--allow-legacy-replay", action="store_true", help="Explicit historical replay; cannot be combined with real_totem")
    run.add_argument("--system-id", help="Declared identity of the external system; not automatic authentication")
    run.add_argument("--system-version", help="Declared external product/model version")
    run.add_argument("--out", default="local-runs/single")
    batch = sub.add_parser("run-suite", help="执行固定套件，保留全部成功、失败和未完成尝试")
    batch.add_argument("--suite", required=True, help="Frozen suite JSON with evaluation policy")
    batch.add_argument("--instances", required=True, help="Maintainer-only evaluator instance directory")
    batch_source = batch.add_mutually_exclusive_group()
    batch_source.add_argument("--mode", default="reference")
    batch_source.add_argument("--adapter-command")
    batch.add_argument("--adapter-timeout", type=float, default=30)
    batch.add_argument("--run-kind", choices=["framework_verification","real_totem"], default="framework_verification")
    batch.add_argument("--allow-legacy-replay", action="store_true")
    batch.add_argument("--system-id")
    batch.add_argument("--system-version")
    batch.add_argument("--out", default="local-runs/suite")
    demop = sub.add_parser("demo", help="完整生成、运行、评分、保存及报告")
    demop.add_argument("--out", default="local-runs/demo")
    demop.add_argument("--seeds", default="0,7")
    demop.add_argument("--modes", help="逗号分隔；默认采用所选场景的全部诊断模式")
    demop.add_argument("--scenario", default="rescheduling", help="rescheduling、dinner、meeting 或 expense")
    reportp = sub.add_parser("report", help="从实际results.json重新生成离线报告")
    reportp.add_argument("results")
    reportp.add_argument("--out", required=True)
    exportp = sub.add_parser("export-postgres", help="将已校验的SQLite快照导出为可重复导入的SQL")
    exportp.add_argument("--database", required=True)
    exportp.add_argument("--out", required=True)
    exportp.add_argument("--batch-runs", type=int, default=24)
    args = parser.parse_args(argv)
    try:
        if args.command == "catalog":
            from .scenarios import catalog, recipes
            print(json.dumps({"components":catalog(args.scenario),"recipes":recipes(args.scenario)},ensure_ascii=False,indent=2))
        elif args.command == "scenarios":
            from .scenarios import list_scenarios
            print(json.dumps({"scenarios": list_scenarios()}, ensure_ascii=False, indent=2))
        elif args.command == "generate":
            from .scenarios import compile_recipe, recipes
            if args.recipe:
                recipe = read_json(args.recipe)
            else:
                choices = [r for r in recipes() if r["id"] == args.recipe_id]
                if not choices:raise ValueError(f"Unknown recipe: {args.recipe_id}")
                recipe = choices[0]
            instance = compile_recipe(recipe,args.seed)
            paths = export_instance(instance,args.out)
            print(json.dumps({"id":instance["id"],"manifest":instance["manifest"],"files":paths},ensure_ascii=False,indent=2))
        elif args.command == "validate":
            from .scenarios import validate_instance
            errors = validate_instance(read_json(args.instance))
            print(json.dumps({"valid":not errors,"errors":errors},ensure_ascii=False,indent=2))
            return 1 if errors else 0
        elif args.command == "run":
            return run_one(args)
        elif args.command == "run-suite":
            return run_suite(args)
        elif args.command == "demo":return demo(args)
        elif args.command == "report":
            from .report import render_report
            render_report(read_json(args.results),args.out)
            print(json.dumps({"report":args.out},ensure_ascii=False))
        elif args.command == "export-postgres":
            from .postgres_export import export_sql
            paths = export_sql(args.database, args.out, args.batch_runs)
            print(json.dumps({"sql_files":[str(p) for p in paths], "manifest":str(Path(args.out)/"manifest.json")},ensure_ascii=False,indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error":type(exc).__name__,"message":str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
