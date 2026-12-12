"""Development-only clock and source-data probes. No generated code is run.

Run with python -m probes.clock --are ../are-readonly --envscaler ../envscaler-readonly
The isolated child imports only the two reviewed, hash-pinned ARE modules.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import resource
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

Row = dict[str, Any]
ARE = "e51adc1c22a5fd3a1f047292fe13b4024f28dfbe"
ENV = "7ab81e557c5992d62d4533e81bfec3d2ca0ae24b"
SHAS = {
    "time_manager": "528648e4507eecc9b59cdda71693bb961bcd89dba6d9ab2bdd41dac6d878f76e",
    "priority_queue": "808b6fedc0e70042a350af1d50f5407a54a4f390ed4b00a2aa57519f1a0c60c3",
    "expense": "5977bda0b941a9111b290cbf5ffd6d70678a36ddc499b8f153826fd22999337e",
}


def checked(path: Path, kind: str) -> bytes:
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != SHAS[kind]:
        raise ValueError(f"unreviewed {kind} file")
    return content


def are_modules(root: Path) -> Row:
    # The modules contain only stdlib imports. Disallow stale pyc or source
    # substitution by checking bytes and using a fresh isolated module namespace.
    from tempfile import TemporaryDirectory

    modules: Row = {}
    with TemporaryDirectory() as folder:
        for name in ("time_manager", "priority_queue"):
            dest = Path(folder) / f"{name}.py"
            dest.write_bytes(checked(root / "are" / "simulation" / dest.name, name))
            spec = importlib.util.spec_from_file_location(name, dest)
            if spec is None or spec.loader is None:
                raise ImportError(name)
            obj = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(obj)
            modules[name] = obj
    return modules


def isolated_clock(root: Path, program: Row) -> Row:
    modules = are_modules(root)
    clock = modules["time_manager"].TimeManager()
    # Ensure a non-zero paused offset for all timer resolutions.
    clock.reset(-1.0)
    clock.add_offset(1.0)
    clock.pause()
    queue = modules["priority_queue"].PriorityQueue(fields=["due", "alias"])
    for due, alias in reversed(program["events"]):
        queue.put(SimpleNamespace(due=due, alias=alias))
    ticks = []
    for _ in range(program["steps"]):
        now = round(clock.time())
        deliveries = []
        while queue.peek() is not None and queue.peek().due <= now:
            deliveries.append(queue.get().alias)
        ticks.append([now, deliveries])
        clock.add_offset(program["period"])
    return {
        "ticks": ticks,
        "peak_rss_kib_linux": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def native_clock(program: Row) -> list:
    events = sorted(program["events"], reverse=True)
    ticks = []
    for idx in range(program["steps"]):
        now = idx * program["period"]
        deliveries = []
        while events and events[-1][0] <= now:
            deliveries.append(events.pop()[1])
        ticks.append([now, deliveries])
    return ticks


def projected(s: Row, start: datetime, ticks: list) -> Row:
    from dbe.detect import detect
    from dbe.models import EvaluationSpec
    from dbe.oracle import packet
    from dbe.planner import plan
    from dbe.runtime import invoke
    from dbe.wire import digest

    spec = EvaluationSpec.model_validate({}).model_dump()
    by_id = {event["id"]: event for event in s["observations"]}
    prefix = {**s, "observations": []}
    seen = set()
    consumed = set()
    dispatches = []
    manifest = []
    delays = []
    missed = {}
    for seconds, arrivals in ticks:
        now = (start + timedelta(seconds=seconds)).isoformat()
        prefix["observations"].extend(by_id[alias] for alias in arrivals)
        # Publicly scheduled fixed queries are known. No suffix delivery reaches detection.
        changes = [x for x in detect(prefix) if x["at"] <= now]
        proposed, lost = plan(prefix, changes, spec)
        for event in changes:
            if event["positive"] and event["id"] not in seen:
                seen.add(event["id"])
                delays.append(
                    [
                        event["delivery"],
                        round(
                            (
                                datetime.fromisoformat(now)
                                - datetime.fromisoformat(event["at"])
                            ).total_seconds()
                        ),
                    ]
                )
        for delivery, reason in lost.items():
            if reason == "missed_window":
                missed[delivery] = reason
        query = {
            "at": now,
            "valid_at": now,
            "question": s["question"],
            "budget": spec["budget"],
        }
        view = packet(prefix, query)
        manifest.append([seconds, arrivals, digest(view)])
        for task in proposed:
            if (
                task["channel"] != "dynamic"
                or task["at"] > now
                or task["id"] in consumed
            ):
                continue
            consumed.add(task["id"])
            if task["at"] < now:
                # A batch planner may reconstruct a query whose time has already
                # passed. No late substitution is counted as an online success.
                superseded = any(
                    x["positive"]
                    and task["at"] < x["at"] <= now
                    and set(task["trigger"]["fields"]) & set(x["fields"])
                    for x in changes
                )
                missed[task["trigger"]["delivery"]] = (
                    "missed_window" if superseded else "late_tick"
                )
                continue
            result = invoke("rule", view)
            if not result["answer"]:
                raise RuntimeError("delivery failed")
            dispatches.append(
                [
                    task["trigger"]["delivery"],
                    seconds,
                    result["answer"]["fields"]["location"]["value"],
                ]
            )
    return {
        "effective_order": [i for _, ids in ticks for i in ids],
        "projected_ticks": len(manifest),
        "projection_digest": digest(manifest),
        "lag_seconds": delays,
        "dynamic_queries": dispatches,
        "missed": missed,
    }


def clock_trial(root: Path, interpreter: Path) -> Row:
    from dbe.scenarios import dinner
    from dbe.wire import digest

    s = dinner(transient=True)
    start = datetime.fromisoformat(s["fixed"][0])
    events = [
        [
            int((datetime.fromisoformat(x["available_at"]) - start).total_seconds()),
            x["id"],
        ]
        for x in s["observations"]
    ]
    cases = []
    # Warm up shared imports once. Worker launch remains in the treatment cost.
    projected(s, start, [])
    for period in (60, 300):
        program = {"period": period, "steps": 2100 // period + 1, "events": events}
        begin = time.perf_counter()
        native = projected(s, start, native_clock(program))
        native_ms = 1000 * (time.perf_counter() - begin)
        begin = time.perf_counter()
        child = subprocess.run(
            [
                str(interpreter),
                "-I",
                "-S",
                str(Path(__file__).resolve()),
                "--clock-child",
                str(root.resolve()),
            ],
            input=json.dumps(program),
            capture_output=True,
            check=True,
            text=True,
            timeout=15,
            env={"LC_ALL": "C.UTF-8"},
        )
        raw = json.loads(child.stdout)
        treatment = projected(s, start, raw["ticks"])
        elapsed = 1000 * (time.perf_counter() - begin)
        diffs = {
            k: [native[k], treatment[k]] for k in native if native[k] != treatment[k]
        }
        if diffs:
            raise ValueError(f"ARE differs: {diffs}")
        if period == 60 and not any(
            val == "C" for _, _, val in treatment["dynamic_queries"]
        ):
            raise ValueError("missing fine transient opportunity")
        if period == 300 and (
            treatment["dynamic_queries"]
            or "missed_window" not in treatment["missed"].values()
        ):
            raise ValueError("coarse clock must report a missed transient")
        cases.append(
            {
                "period": period,
                "program": digest(program),
                "native": native,
                "are": treatment,
                "diff": diffs,
                "native_ms": round(native_ms, 3),
                "are_ms_including_worker": round(elapsed, 3),
                "are_peak_rss_kib_linux": raw["peak_rss_kib_linux"],
            }
        )
    return {
        "revision": ARE,
        "license": "MIT",
        "scenario": digest(s),
        "cases": cases,
        "code_executed": ["TimeManager", "PriorityQueue"],
    }


def unique(entries: list[tuple[str, Any]]) -> Row:
    result: Row = {}
    for key, value in entries:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def intake(raw: Row) -> Row:
    """Allowlisted, code-free intake of the synthetic expense family only."""
    from dbe.wire import digest

    if set(raw) != {
        "env_class_name",
        "env_id",
        "task_id",
        "init_config",
        "task",
        "checklist_with_func",
    }:
        raise ValueError("bad envelope")
    if raw["env_class_name"] != "CorporateExpenseReimbursementSystem":
        raise ValueError("unreviewed domain")
    for key in ("env_id", "task_id", "task"):
        if not isinstance(raw[key], str) or not 0 < len(raw[key]) <= 16384:
            raise ValueError("bad task metadata")
    config = raw["init_config"]
    if (
        type(config) is not dict
        or set(config) != {"claims", "documents", "users", "init_config"}
        or not all(isinstance(v, dict) for v in config.values())
    ):
        raise ValueError("invalid configuration")
    claims = config["claims"]
    if not 2 <= len(claims) <= 80 or config["init_config"]:
        raise ValueError("unexpected cardinality")
    cents = []
    for key in sorted(claims):
        claim = claims[key]
        if type(claim) is not dict or set(claim) != {
            "amount",
            "approval_history",
            "approver_id",
            "claim_id",
            "claimant_id",
            "description",
            "document_id",
            "status",
            "submission_date",
        }:
            raise ValueError("invalid claim")
        if not isinstance(claim["approval_history"], list) or any(
            type(v) is not str
            for k, v in claim.items()
            if k not in {"amount", "approval_history"}
        ):
            raise ValueError("invalid claim metadata")
        x = claim["amount"]
        if type(x) not in (int, float) or not math.isfinite(x) or not 0 < x < 10**8:
            raise ValueError("invalid amount")
        amount = Decimal(str(x)) * 100
        if amount != int(amount):
            raise ValueError("fractional cent")
        cents.append(int(amount))
    checks = raw["checklist_with_func"]
    if type(checks) is not list or not all(
        type(x) is dict
        and set(x) == {"check_item", "check_func"}
        and all(type(v) is str for v in x.values())
        for x in checks
    ):
        raise ValueError("invalid quarantine metadata")
    # Never include natural-language instructions or arbitrary code in an input.
    return {
        "task_fingerprint": digest([raw["env_id"], raw["task_id"], raw["task"]]),
        "pair": cents[:2],
        "quarantined": len(checks),
        "state": "PENDING_REVIEW",
    }


def expense_trial(root: Path) -> Row:
    from dbe.engine import build
    from dbe.scenarios import generate
    from dbe.wire import digest

    start = time.perf_counter()
    source = (
        root
        / "interact_with_env"
        / "envscaler_env"
        / "data"
        / "rl_scenario_metadata.json"
    )
    raw = json.loads(checked(source, "expense"), object_pairs_hook=unique)
    candidates = [
        r for r in raw if r["env_class_name"] == "CorporateExpenseReimbursementSystem"
    ]
    projected_rows = []
    refused: Counter[str] = Counter()
    for r in candidates:
        try:
            projected_rows.append(intake(r))
        except ValueError as exc:
            refused[str(exc)] += 1
    if not projected_rows:
        raise ValueError("nothing to compare")
    ingestion_ms = (time.perf_counter() - start) * 1000
    # No generated checker enters DBE, even for the first dry-run case.
    probe = {
        **candidates[0],
        "checklist_with_func": [{"check_item": "x", "check_func": "CANARY_NOT_CODE"}],
    }
    if "CANARY" in json.dumps(intake(probe)):
        raise ValueError("quarantine leak")

    def run(pair: list[int], i: int) -> Row:
        scenario = generate("expense", i + 1)
        scenario["question"] = "两张票据合计多少分？请逐一附上凭证。"
        for event in scenario["observations"]:
            amount = (
                pair[0]
                if event["event_id"] == "e1"
                else pair[1]
                if event["event_id"] == "e2"
                else pair[0] + 5000
            )
            if event["event_id"] in ("e1", "e2", "e3"):
                event["text"] = event["text"].split("=")[0] + "=" + str(amount)
        bundle = build(scenario)
        valid = [t for t in bundle["tasks"] if t["status"] == "VALIDATED"]
        return {
            "scenario": digest(scenario),
            "generated": len(bundle["tasks"]),
            "validated": len(valid),
            "obligations": sorted(
                {
                    (t["capability"], tuple(t["trigger"]["fields"]))
                    for t in valid
                    if t["trigger"]
                }
            ),
        }

    rows = []
    native_time = source_time = 0.0
    for i, entry in enumerate(projected_rows):
        start = time.perf_counter()
        authored = run([10000, 8000], i)
        native_time += time.perf_counter() - start
        start = time.perf_counter()
        projected_case = run(entry["pair"], i)
        source_time += time.perf_counter() - start
        rows.append(
            {
                "task_fingerprint": entry["task_fingerprint"],
                "authored": authored,
                "projected": projected_case,
                "different_metrics": [
                    k
                    for k in ("generated", "validated", "obligations")
                    if authored[k] != projected_case[k]
                ],
            }
        )
    left = {item for r in rows for item in r["authored"]["obligations"]}
    right = {item for r in rows for item in r["projected"]["obligations"]}
    return {
        "revision": ENV,
        "code_license": "MIT",
        "input": SHAS["expense"],
        "source_rows": len(raw),
        "scoped_rows": len(candidates),
        "refused": dict(refused),
        "pending_review": len(rows),
        "quarantined_functions": sum(e["quarantined"] for e in projected_rows),
        "canary_excluded": True,
        "new_obligations": sorted(right - left),
        "generation_executed": False,
        "ingest_ms": round(ingestion_ms, 3),
        "authored_ms": round(native_time * 1000, 3),
        "projected_ms": round(source_time * 1000, 3),
        "cases": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--are", type=Path)
    ap.add_argument("--envscaler", type=Path)
    ap.add_argument("--clock-child", type=Path)
    ap.add_argument("--clock-python", type=Path, default=Path(sys.executable))
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if args.clock_child:
        print(json.dumps(isolated_clock(args.clock_child, json.load(sys.stdin))))
        return
    result: Row = {"schema": "comparison/1", "source_digests": SHAS}
    if args.are:
        result["are"] = clock_trial(args.are, args.clock_python)
    if args.envscaler:
        result["envscaler"] = expense_trial(args.envscaler)
    result["process_peak_rss_kib_linux"] = resource.getrusage(
        resource.RUSAGE_SELF
    ).ru_maxrss
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.write_text(output, encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
