"""Run DBE's own signed synthetic suites and export a deterministic merchant view.

From the DBE checkout: python -m probes.merchant_matrix --out matrix.json
Standalone: PYTHONPATH=repo repo/.local/ci-env/bin/python merchant_matrix.py
Use --families dinner meeting document expense preference to override families.
Add --archive /path/to/new-directory for a fresh full audit bundle.
Run python -m dbe.archive /path/to/new-directory for no-call audit.

The underlying DBE signing key never leaves this process. The output is a
deterministic view of verified results, not a portable signature or an archive.
Rerun the generator for independent reproduction. Use only synthetic recipes.
"""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path
from secrets import token_bytes
from typing import Any

from dbe.archive import LocalArchive, audit
from dbe.engine import VERSION, build, replay, run, sign, verify
from dbe.models import Budget
from dbe.oracle import packet
from dbe.planner import branch
from dbe.scenarios import FAMILIES, components, compose, generate
from dbe.wire import digest

Row = dict[str, Any]
DEFAULT_FAMILIES = ("dinner", "meeting", "document", "expense", "preference")
CANDIDATES = ("rule", "latest", "keyword")
SPEC = {"strategy": "reserved", "quota": 64, "delay": 30}
BUDGET = Budget.model_validate({}).model_dump()
BASE = {"id": "base", "title": "原始场景", "requires": []}


def require(ok: bool, error: str) -> None:
    if not ok:
        raise ValueError(error)


def split_fields(scene: Row) -> Row:
    """Split compound assertions and preserve event identity across redelivery.

    Only the synthetic assignment grammar is supported. The changed evidence
    identifiers are intentional. Never apply this normalisation to actual feeds.
    """
    adapted = deepcopy(scene)
    rows = []
    for row in scene["observations"]:
        verb, _, data = row["text"].partition(" ")
        if ";" not in data:
            rows.append(deepcopy(row))
            continue
        require(verb in ("确认", "更正"), "unsupported compound declaration")
        for assignment in data.split(";"):
            name, sep, value = assignment.partition("=")
            require(bool(name and sep and value), "invalid compound declaration")
            rows.append(
                {
                    **row,
                    "id": f"{row['id']}-{name}",
                    "event_id": f"{row['event_id']}-{name}",
                    "text": f"{verb} {assignment}",
                }
            )
    adapted["observations"] = rows
    return adapted


def materials(scene: Row, component: Row) -> tuple[Row, str, str]:
    names = (
        [] if component["id"] == "base" else [*component["requires"], component["id"]]
    )
    try:
        return compose(scene, names), "", ""
    except ValueError as exc:
        rejection = str(exc)
        if rejection == "Protected facts require single-field observations":
            return (
                compose(split_fields(scene), names),
                "原始材料包含多个字段。按字段拆分合成证据并保留重复投递关系，再测试单字段权限。",
                rejection,
            )
        if rejection.startswith("Masked or ambiguous field:"):
            return (
                compose(scene, ["correction", *names]),
                "原始场景结束时字段没有确定值。先追加局部更正，使字段有明确取值，再测试该变体。",
                rejection,
            )
        raise


def check_binding(bundle: Row, component: Row) -> list[Row]:
    """Check that the requested events were materialised and actually exercised."""
    events = bundle["scenario"]["observations"]
    selected = bundle["scenario"]["components"]
    if component["id"] == "base":
        require(not selected, "base must have no extensions")
        return []
    require(selected[-1] == component["id"], "unexpected final component")
    registry = {c["id"]: c for c in components()}
    witnesses = []
    for name, event in zip(selected, events[-len(selected) :], strict=True):
        targets = [
            target
            for target in bundle["targets"]
            if target["delivery"] in (event["id"], "start:" + event["id"])
        ]
        positive = registry[name]["validation"] == "positive"
        require(
            bool(targets) and any(t["positive"] for t in targets) == positive,
            f"missing component effect: {name}",
        )
        require(
            any(
                t["at"] > event["valid_from"] and t["at"] > event["available_at"]
                for t in bundle["tasks"]
            ),
            f"no subsequent task: {name}",
        )
        witnesses.append(
            {
                "component": name,
                "delivery": event["id"],
                "event": event["event_id"],
                "positive": positive,
                "at": targets[-1]["at"],
            }
        )
    return witnesses


def execute(
    release: Row, candidate: str, key: bytes, archive: LocalArchive | None
) -> Row:
    report = run(release, candidate, key, mode="snapshot")
    require(replay(report, release, key) == report, "replay drift")
    quality = report["quality"]
    require(
        not quality["gaps"] and quality["stages"]["scored"] == quality["targets"],
        "dynamic target missing",
    )
    records = []
    bundle = release["bundle"]
    scene = bundle["scenario"]
    lookup = {event["id"]: event for event in scene["observations"]}
    for row, task in zip(report["rows"], bundle["tasks"], strict=True):
        projected = packet(branch(scene, task), task)
        visible = [o["id"] for o in projected["observations"]]
        reconstructed = {
            "query": scene["question"],
            "entity": scene["entity"],
            "fields": scene["fields"],
            "principal": scene["principal"],
            "recipient": scene["recipient"],
            "purpose": scene["purpose"],
            "knowledge_as_of": row["at"],
            "valid_at": task["valid_at"],
            "observations": [lookup[i] for i in visible],
            "budget": BUDGET,
        }
        require(
            reconstructed == projected and digest(projected) == row["request_digest"],
            "cannot reconstruct candidate input from projected delivery IDs",
        )
        attempts = row["attempts"]
        require(
            len(attempts) == 1
            and attempts[0]["status"] == "ok"
            and attempts[0]["calls"] == 1
            and attempts[0]["request_digest"] == row["request_digest"]
            and attempts[0]["submission_digest"] == digest(row["answer"])
            and row["answer"] is not None,
            "missing or inconsistent answer",
        )
        records.append(
            {
                "item": row["item"],
                "at": row["at"],
                "valid_at": task["valid_at"],
                "visible": visible,
                "channel": row["channel"],
                "reference": {
                    k: row["reference"][k]
                    for k in ("fields", "foreign_evidence", "review")
                },
                "answer": row["answer"],
                "verdict": {
                    field: row["verdict"][field]
                    for field in ("passed", "fields", "reasons", "violations")
                },
            }
        )
    metrics = report["metrics"]
    require(metrics["total"] == len(records) > 0, "incomplete run")
    if archive is not None:
        archive.append(release, report)
    return {
        "passed": metrics["passed"],
        "total": metrics["total"],
        "replayed": True,
        "rows": records,
    }


def variant(base: Row, component: Row, key: bytes, archive: LocalArchive | None) -> Row:
    cid = component["id"]
    source = {
        **base,
        "id": f"merchant-{base['family']}-{cid}",
        "title": f"{base['title']} · {component['title']}",
    }
    result: Row = {"id": cid, "title": component["title"]}
    try:
        scene, reason, rejected = materials(source, component)
    except ValueError as exc:
        return {
            **result,
            "status": "blocked",
            "reason": str(exc),
            "scenario": source,
            "components": [*component["requires"], cid],
            "runs": {},
        }
    bundle = build(scene, **SPEC)
    witnesses = check_binding(bundle, component)
    release = sign(bundle, key)
    require(verify(release, key), "release verification failed")
    runs = {c: execute(release, c, key, archive) for c in CANDIDATES}
    adjustment = "none"
    if rejected:
        adjustment = (
            "split_fields"
            if rejected.startswith("Protected facts")
            else "add_correction"
        )
    return {
        **result,
        "status": "completed",
        "reason": reason,
        "initialRejection": rejected,
        "adjustment": adjustment,
        "requested": [] if cid == "base" else [*component["requires"], cid],
        "components": scene["components"],
        "scenario": scene,
        "witnesses": witnesses,
        "release_id": release["id"],
        "digest": release["digest"],
        "runs": runs,
    }


def matrix(names: list[str], archive: LocalArchive | None = None) -> Row:
    require(len(names) == len(set(names)) > 0, "families must be unique")
    key = token_bytes(32)
    groups = []
    for family in names:
        base = generate(family)
        variants = [variant(base, c, key, archive) for c in [BASE, *components()]]
        groups.append(
            {
                "id": family,
                "title": base["title"],
                "question": base["question"],
                "fields": base["fields"],
                "variants": variants,
            }
        )
    cases = [v for group in groups for v in group["variants"]]
    valid = [v for v in cases if v["status"] == "completed"]
    require(
        len({digest(v["scenario"]["observations"]) for v in valid}) == len(valid),
        "duplicate event history",
    )
    by_candidate = {
        c: {
            field: sum(v["runs"][c][field] for v in valid)
            for field in ("passed", "total")
        }
        for c in CANDIDATES
    }
    summary = {
        "cases": len(cases),
        "completed": len(valid),
        "adjusted": sum(bool(v["reason"]) for v in valid),
        "runs": sum(len(v["runs"]) for v in valid),
        "questions": by_candidate["rule"]["total"],
        "attempts": sum(counts["total"] for counts in by_candidate.values()),
        "byCandidate": by_candidate,
    }
    return {
        "engine": VERSION,
        "spec": SPEC,
        "budget": BUDGET,
        "candidates": list(CANDIDATES),
        "summary": summary,
        "families": groups,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--families", nargs="+", choices=FAMILIES, default=list(DEFAULT_FAMILIES)
    )
    parser.add_argument("--out", type=Path, default=Path("matrix.json"))
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    archive = None
    if args.archive:
        args.archive.mkdir(parents=True, exist_ok=False, mode=0o700)
        archive = LocalArchive(args.archive / "executions.jsonl.gz")
    try:
        data = matrix(args.families, archive)
    finally:
        if archive is not None:
            manifest = archive.seal()
    if archive is not None:
        checks = audit(archive.path, manifest)
        summary = data["summary"]
        require(
            checks["releases"] == summary["completed"]
            and checks["runs"] == summary["runs"]
            and checks["attempts"] == summary["attempts"],
            "archive incomplete",
        )
        record = {"archive": manifest, "summary": summary, "view_digest": digest(data)}
        (args.archive / "comparison.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(checks))
    output = json.dumps(
        data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    args.out.write_text(output + "\n", encoding="utf-8")
    print(json.dumps(data["summary"], ensure_ascii=False))
    if data["summary"]["cases"] != data["summary"]["completed"]:
        raise SystemExit("Some configurations were blocked. See variant.reason.")


if __name__ == "__main__":
    main()
