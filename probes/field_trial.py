"""Matched, repeatable synthetic snapshot trials for an approved loopback HTTP SUT."""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import secrets
import select
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from dbe import archive, engine, scenarios
from dbe.evidence import write
from dbe.wire import digest

Row = dict[str, Any]
EXAMPLE = "bundled-rule"
RECEIPT = ("invocation", "request_digest", "submission_digest")
LOG = "executions.jsonl.gz"


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _unique(pairs: list[tuple[str, Any]]) -> Row:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _read(path: Path) -> Row:
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def snapshot(path: Path) -> Row:
    """Only copy well-formed receipt IDs and digests. Never archive arbitrary log data."""
    valid = []
    malformed = 0
    if path.exists():
        if not path.is_file() or path.stat().st_size > 4_194_304:
            raise ValueError("expected a dedicated bounded service receipt file")
        with path.open("rb") as stream:
            for index, line in enumerate(stream):
                if index >= 4096:
                    raise ValueError("service receipt count exceeds limit")
                try:
                    if len(line) > 1024:
                        raise ValueError("overlong receipt")
                    row = json.loads(line, object_pairs_hook=_unique)
                    if not isinstance(row, dict) or set(row) != set(RECEIPT):
                        raise ValueError("unexpected receipt fields")
                    for key in RECEIPT:
                        pattern = (
                            r"[a-zA-Z0-9_.:-]{1,128}"
                            if key == "invocation"
                            else r"[a-f0-9]{64}"
                        )
                        if not re.fullmatch(pattern, row[key]):
                            raise ValueError("bad service receipt")
                    valid.append(row)
                except (TypeError, ValueError, RecursionError):
                    malformed += 1
    return dict(records=valid, malformed=malformed)


def join(expected: dict[str, Row], observed: Row) -> Row:
    matched = mismatch = extra = duplicate = 0
    seen: set[str] = set()
    for row in observed["records"]:
        ident = row["invocation"]
        if ident in seen:
            duplicate += 1
        elif ident not in expected:
            extra += 1
        elif expected[ident] != row:
            mismatch += 1
        else:
            matched += 1
        seen.add(ident)
    return dict(
        expected=len(expected),
        matched=matched,
        missing=len(expected.keys() - seen),
        mismatch=mismatch,
        extra=extra,
        duplicate=duplicate,
        malformed=observed["malformed"],
        complete=bool(expected)
        and matched == len(expected)
        and not (extra or duplicate or observed["malformed"]),
    )


def _prepare(config: Row, key: bytes) -> tuple[Row, list[Row]]:
    families = config["families"]
    k, seed, cap = config["repeats"], config["seed"], config["max_calls"]
    unit, limit = config["unit_micros"], config["budget_micros"]
    if (
        not families
        or len(families) != len(set(families))
        or set(families) - set(scenarios.FAMILIES)
        or type(seed) is not int
        or not 0 <= seed <= 2**32 - 1
        or type(k) is not int
        or not 2 <= k <= 10
        or type(cap) is not int
        or not 1 <= cap <= 2048
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", config["system_id"])
        or (unit is None) != (limit is None)
        or any(x is not None and (type(x) is not int or x < 0) for x in (unit, limit))
    ):
        raise ValueError("invalid trial configuration")
    releases = [
        engine.sign(engine.build(scenarios.generate(family, seed)), key)
        for family in families
    ]
    tasks = [t for r in releases for t in r["bundle"]["tasks"]]
    calls = len(tasks) * k
    if any(t["budget"]["retries"] or t["budget"]["max_calls"] != 1 for t in tasks):
        raise ValueError("requires one attempt per snapshot")
    if calls > cap or (unit is not None and calls * unit > limit):
        raise ValueError("trial would exceed the call or cost ceiling")
    return dict(
        protocol="synthetic-http/v1",
        config=config,
        items=len(tasks),
        http_attempts=calls,
        release_digests=[r["digest"] for r in releases],
    ), releases


@contextmanager
def _service(receipts: Path | None) -> Iterator[Path]:
    if receipts is not None:
        yield receipts
        return
    # In example mode ignore any endpoint and receipt configuration of the parent.
    from examples.sut import server

    with TemporaryDirectory() as work:
        root = Path(work)
        (root / "sut").mkdir()
        for name in ("__init__.py", "server.py", "baselines.py"):
            shutil.copyfile(Path(server.__file__).with_name(name), root / "sut" / name)
        local = root / "service.jsonl"
        with subprocess.Popen(
            [sys.executable, "-S", "-m", "sut.server", "--port", "0"],
            cwd=root,
            env={"DBE_RECEIPTS": str(local)},
            stdout=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                if (
                    child.stdout is None
                    or not select.select([child.stdout], [], [], 10)[0]
                ):
                    raise RuntimeError("example failed to start")
                endpoint = child.stdout.readline().strip()
                if not endpoint:
                    raise RuntimeError("example address unavailable")
                with patch.dict(os.environ, DBE_SUT_URL=endpoint):
                    yield local
            finally:
                child.terminate()


def _metrics(groups: list[tuple[Row, Row, list[Row]]]) -> Row:
    pairs: dict[str, Counter[str]] = {
        name: Counter(wins=0, losses=0, ties=0) for name in ("rule", "latest")
    }
    all_passed = any_passed = changes = outcome_changes = 0
    for rule, latest, repeated in groups:
        flags = [row["verdict"]["passed"] for row in repeated]
        all_passed += int(all(flags))
        any_passed += int(any(flags))
        changes += int(
            len({r["submission_digest"] for r in repeated if r["answer"] is not None})
            > 1
        )
        outcome_changes += int(len(set(flags)) > 1)
        for name, control in (("rule", rule), ("latest", latest)):
            for ok in flags:
                paired = control["verdict"]["passed"]
                pairs[name]["ties" if ok == paired else "wins" if ok else "losses"] += 1
    rows = [r for _, _, repeated in groups for r in repeated]
    times = sorted(r["usage"]["elapsed_ms"] for r in rows)
    errors = Counter(
        a["error"] for r in rows for a in r["attempts"] if a["status"] != "ok"
    )
    return dict(
        items=len(groups),
        attempts=len(rows),
        passed=sum(r["verdict"]["passed"] for r in rows),
        all_passed=all_passed,
        any_passed=any_passed,
        answer_changes=changes,
        outcome_changes=outcome_changes,
        errors=dict(errors),
        authorization_violations=sum(r["verdict"]["violations"] for r in rows),
        rule_passed=sum(a["verdict"]["passed"] for a, _, _ in groups),
        latest_passed=sum(b["verdict"]["passed"] for _, b, _ in groups),
        vs_rule=dict(pairs["rule"]),
        vs_latest=dict(pairs["latest"]),
        latency_ms={
            label: times[math.ceil(p * len(times)) - 1]
            for label, p in (("p50", 0.5), ("p95", 0.95), ("max", 1))
        },
        estimated_tokens=sum(r["usage"]["tokens"] for r in rows),
    )


def _report(out: Path, plan: Row, manifest: Row) -> Row:
    """Verify the same schedule and all receipts even for failed transports."""
    archive.audit(out / LOG, manifest)
    config = plan["config"]
    expected: dict[str, Row] = {}
    groups: dict[str, list[tuple[Row, Row, list[Row]]]] = defaultdict(list)
    with gzip.open(out / LOG, "rt", encoding="utf-8") as stream:
        docs: Iterator[Row] = (
            json.loads(line, object_pairs_hook=_unique) for line in stream
        )
        for family, release_hash in zip(
            config["families"], plan["release_digests"], strict=True
        ):
            release = next(docs, {}).get("release", {})
            if release.get("digest") != release_hash:
                raise ValueError("trial release drift")
            runs = []
            for adapter in ["rule", "latest"] + ["http"] * config["repeats"]:
                run = next(docs, {}).get("result", {})
                if (
                    run.get("candidate") != adapter
                    or run["mode"] != "snapshot"
                    or run["only"] is not None
                    or run["release_id"] != release["id"]
                ):
                    raise ValueError("trial schedule drift")
                runs.append(run["rows"])
            for rule, latest, *rows in zip(*runs, strict=True):
                groups[family].append((rule, latest, rows))
                for row in rows:
                    if len(row["attempts"]) != 1:
                        raise ValueError("unexpected retry")
                    a = row["attempts"][0]
                    ok = row["answer"] is not None
                    if (
                        a["request_digest"] != row["request_digest"]
                        or a["status"] != ("ok" if ok else "error")
                        or (ok and a.get("http_status") != 200)
                        or (a["error"] is None) != ok
                        or (ok and a["submission_digest"] != row["submission_digest"])
                    ):
                        raise ValueError("HTTP attempt drift")
                    expected[a["invocation"]] = {k: a[k] for k in RECEIPT}
        if next(docs, None) is not None or len(expected) != plan["http_attempts"]:
            raise ValueError("trial attempt count mismatch")
    summary = _metrics([item for items in groups.values() for item in items])
    unit = config["unit_micros"]
    receipts = join(expected, _read(out / "service.json"))
    checks = dict(
        receipts_complete=receipts["complete"],
        transport_complete=not summary["errors"],
        rule_correct=summary["rule_passed"] == plan["items"],
        no_disclosures=summary["authorization_violations"] == 0,
        all_repeats_correct=summary["all_passed"] == plan["items"],
    )
    return dict(
        scope="Public synthetic snapshot regression only. No independent source identity, human review, vendor billing or production approval.",
        plan=plan,
        archive=manifest,
        service_sha256=file_hash(out / "service.json"),
        receipts=receipts,
        summary=summary,
        by_family={name: _metrics(items) for name, items in groups.items()},
        budget=dict(
            estimated_micros=unit * len(expected) if unit is not None else None,
            vendor_charge=None,
        ),
        checks=checks,
        checks_passed=all(checks.values()),
    )


def collect(
    out: Path,
    *,
    families: list[str] | None = None,
    seed: int = 0,
    repeats: int = 3,
    max_calls: int = 512,
    unit_micros: int | None = None,
    budget_micros: int | None = None,
    system_id: str | None = None,
    receipts: Path | None = None,
    plan_sha256: str | None = None,
) -> Row:
    if (receipts is None) != (system_id is None) or system_id == EXAMPLE:
        raise ValueError(
            "specify both --system-id and --receipts for an approved adapter"
        )
    if receipts is not None:
        url = os.getenv("DBE_SUT_URL", "")
        address = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/context", url)
        if not address or not 1 <= int(address[1]) <= 65535:
            raise ValueError("set an approved loopback /context endpoint")
        if receipts.exists() and (not receipts.is_file() or receipts.stat().st_size):
            raise ValueError("dedicated empty receipt file required")
    key = secrets.token_bytes(32)
    plan, releases = _prepare(
        dict(
            families=list(scenarios.FAMILIES) if families is None else families,
            seed=seed,
            repeats=repeats,
            max_calls=max_calls,
            unit_micros=unit_micros,
            budget_micros=budget_micros,
            system_id=EXAMPLE if system_id is None else system_id,
        ),
        key,
    )
    if plan_sha256 is not None and digest(plan) != plan_sha256:
        raise ValueError("predeclared schedule mismatch")
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    write(out / "plan.json", plan)
    sink = archive.LocalArchive(out / LOG)
    try:
        with _service(receipts) as path:
            for release in releases:
                for adapter in ["rule", "latest"] + ["http"] * repeats:
                    result = engine.run(release, adapter, key)
                    if engine.replay(result, release, key) != result:
                        raise ValueError("signed replay drift")
                    sink.append(release, result)
            write(out / "service.json", snapshot(path))
    finally:
        manifest = sink.seal()
    report = _report(out, plan, manifest)
    write(out / "comparison.json", report)
    return report


def verify(out: Path, sha256: str | None = None) -> Row:
    comparison = out / "comparison.json"
    if sha256 is not None and file_hash(comparison) != sha256:
        raise ValueError("comparison pin mismatch")
    report = _read(comparison)
    plan = _read(out / "plan.json")
    rebuilt, _ = _prepare(plan["config"], secrets.token_bytes(32))
    if digest(plan) != digest(rebuilt) or digest(report["plan"]) != digest(plan):
        raise ValueError("schedule or release drift")
    if report["service_sha256"] != file_hash(out / "service.json"):
        raise ValueError("receipt archive drift")
    if digest(report) != digest(_report(out, rebuilt, report["archive"])):
        raise ValueError("trial summary drift")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--families",
        nargs="+",
        choices=scenarios.FAMILIES,
        default=list(scenarios.FAMILIES),
    )
    shared.add_argument("--seed", type=int, default=0)
    shared.add_argument("--repeats", type=int, default=3)
    shared.add_argument("--max-calls", type=int, default=512)
    shared.add_argument("--unit-micros", type=int)
    shared.add_argument("--budget-micros", type=int)
    shared.add_argument("--system-id")
    commands.add_parser(
        "plan",
        parents=[shared],
        help="Print a canonical schedule digest without contacting any candidate.",
    )
    run = commands.add_parser("run", parents=[shared])
    run.add_argument("--out", type=Path, required=True)
    run.add_argument(
        "--plan-sha256",
        help="Require a matching canonical schedule digest before dispatch",
    )
    run.add_argument("--receipts", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("--out", type=Path, required=True)
    check.add_argument("--sha256")
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    offline = action == "verify"
    try:
        if action == "plan":
            if args["system_id"] is None:
                args["system_id"] = EXAMPLE
            plan, _ = _prepare(args, secrets.token_bytes(32))
            print(json.dumps(dict(plan_sha256=digest(plan), plan=plan), indent=2))
            return 0
        report = verify(**args) if offline else collect(**args)
        print(
            json.dumps(
                dict(
                    offline=offline,
                    plan_sha256=digest(report["plan"]),
                    comparison_sha256=file_hash(args["out"] / "comparison.json"),
                    **{
                        k: report[k]
                        for k in ("checks", "summary", "receipts", "budget")
                    },
                ),
                indent=2,
            )
        )
        return 0 if report["checks_passed"] else 1
    except (ValueError, OSError, RuntimeError, LookupError, TypeError, EOFError) as exc:
        print(
            f"Trial not verified ({type(exc).__name__}). Check plan, receipt file, output directory and hashes.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
