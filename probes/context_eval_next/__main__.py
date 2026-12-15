"""Staged offline evaluation. Use a private directory outside the source tree."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from dbe.context_demo import fixture
from dbe.context_types import Candidate, Demo, Task
from dbe.r3_contract import VERSION
from dbe.wire import digest
from probes.context_confirm import _labels
from probes.context_controls import context_pools
from probes.context_study import POOL_SHA

from .audit import Row, threshold
from .predict import predict
from .score import evaluate

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
POLICY = """context_types context_profiles context_demo context detect engine
    goal_interpreter grading intent intent_v2 models oracle package_review paper_builder
    paper_pool paper_review question_alignment r3_contract requirement_review scenarios
    selection task_trigger wire context_flow context_delivery context_provider runtime planner admission metrics __init__""".split()


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def manifest() -> Row:
    files = list((ROOT / "dbe").glob("*.py"))
    files.extend(HERE.glob("*.py"))
    files.extend(
        [
            HERE / "REGISTER.md",
            ROOT / "totem_bench/__init__.py",
            ROOT / "totem_bench/temporal_protocol.py",
            ROOT / "totem_bench/process_io.py",
            ROOT / "probes/context_study.py",
            ROOT / "probes/context_handoff.py",
            ROOT / "probes/context_controls.py",
            ROOT / "probes/context_confirm.py",
            ROOT / "checks/fixtures/context_development.json",
        ]
    )
    return {str(path.relative_to(ROOT)): _sha(path) for path in sorted(files)}


def _write(path: Path, row: Row) -> str:
    with path.open("x", encoding="utf-8") as fp:
        json.dump(
            row, fp, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        )
        fp.write("\n")
    return _sha(path)


def _read(path: Path, expected: str) -> Any:
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("sealed file has changed")
    return json.loads(raw)


def _fitness() -> tuple[Task, Candidate, list[list[Candidate]]]:
    example = fixture(Demo())
    template = next(c for c in example.candidates if len(c.fields) == 8)
    pools = context_pools()
    if digest(pools) != POOL_SHA:
        raise ValueError("development pool drift")
    batches = [
        [
            template.model_copy(
                update=dict(id=f"A{i:02}", fields={k: template.fields[k] for k in keys})
            )
            for i, keys in enumerate(pool)
        ]
        for pool in pools
    ]
    return example.task, template, batches


def _task(base: Task, brief: str) -> Task:
    return Task.model_validate(
        dict(
            base.model_dump(),
            brief=brief,
            signal="task_start",
            previous_at=None,
            previous_brief=None,
        )
    )


def calibrate() -> Row:
    """Use only the historical development split, without any answers."""
    base, _, batches = _fitness()
    scores = []
    count = 0
    for dev in _labels("development"):
        t = _task(base, dev["brief"])
        for row in predict(t, batches, 0, dev=True)["pools"]:
            arms = row["arms"]
            count += bool(arms["multi"]["output"])
            scores.append(arms["matched"].get("score"))
    cut = threshold(scores, count)
    return dict(
        split="development",
        threshold=cut,
        target=count,
        actual=sum(s is not None and s >= cut for s in scores),
        n=len(scores),
    )


def replay() -> Row:
    """Reuse historical inputs after threshold calibration. Regression only."""
    sources = manifest()
    calibration = calibrate()
    base, template, batches = _fitness()
    pools = [[c.model_dump() for c in batch] for batch in batches]
    facts = {k: [claim.value, claim.evidence] for k, claim in template.fields.items()}
    inputs = []
    labels = []
    predictions = []
    for case in _labels("confirm"):
        task = _task(base, case["brief"])
        inputs.append(dict(task=task.model_dump(), pools=pools))
        labels.append(
            dict(
                scene=task.scene,
                group=case["id"],
                principal=task.principal,
                required=case["must"],
                optional=[case["extra"]],
                forbidden=[],
                facts=facts,
                trigger=True,
            )
        )
        predictions.append(predict(task, batches, calibration["threshold"]))
    results = evaluate(inputs, predictions, labels)
    if sources != manifest():
        raise ValueError("public regression source drift")
    return dict(
        scope="Public R3 confirm regression grouped by brief. Facts from the common clean fixture.",
        calibration=calibration,
        source_pin=digest(sources),
        **results,
    )


def _private(path: Path) -> None:
    if path.resolve().is_relative_to(ROOT) or path.parent.stat().st_mode & 0o077:
        raise ValueError("private path outside checkout required (0700 parent)")


def _locked(args: argparse.Namespace) -> Row:
    start = _read(args.lock, args.anchor)
    if start["manifest"] != manifest():
        raise ValueError("source drift")
    return start


def _forecast(source: list[Row], cut: int) -> list[Row]:
    counts = Counter((x["task"]["scene"], x["task"]["principal"]) for x in source)
    if (
        len(counts) != 40
        or set(counts.values()) != {2}
        or sorted(Counter(s for s, p in counts).values()) != [8] * 5
        or len({(x["task"]["principal"], x["task"]["at"]) for x in source}) != 80
    ):
        raise ValueError("unbalanced sample")
    predictions = []
    for item in source:
        task = Task.model_validate(item["task"])
        batches = [
            [Candidate.model_validate(c) for c in pool] for pool in item["pools"]
        ]
        if (
            task.requirements
            or task.proposals
            or task.count != 50
            or len(batches) != 4
            or any(
                not b or len(b) > 24 or len({c.id for c in b}) != len(b)
                for b in batches
            )
        ):
            raise ValueError("invalid natural-generation experiment")
        predictions.append(predict(task, batches, cut))
    return predictions


def run(args: argparse.Namespace) -> Row:
    if args.stage == "replay":
        return replay()
    if args.stage == "legacy":
        from .legacy import run as legacy

        return legacy()
    if args.stage == "freeze":
        sources = manifest()
        if any(
            len(key) != 64 or set(key) - set("0123456789abcdef")
            for key in (args.inputs_sha, args.labels_sha)
        ):
            raise ValueError("invalid SHA-256")
        output = dict(
            version=VERSION,
            manifest=sources,
            calibration=calibrate(),
            inputs_sha=args.inputs_sha,
            labels_sha=args.labels_sha,
        )
        if sources != manifest():
            raise ValueError("source drift during development calibration")
        return output
    lock = _locked(args)
    _private(args.inputs)
    inputs = _read(args.inputs, lock["inputs_sha"])
    if args.stage == "predict":
        _private(args.out)
        rows = _forecast(inputs, lock["calibration"]["threshold"])
        _locked(args)
        return dict(anchor=args.anchor, predictions=rows)
    _private(args.predictions)
    _private(args.labels)
    predictions = _read(args.predictions, args.predictions_sha)
    if predictions["anchor"] != args.anchor:
        raise ValueError("cross-run predictions")
    labels = _read(args.labels, lock["labels_sha"])
    aggregate = evaluate(inputs, predictions["predictions"], labels)
    _locked(args)
    return dict(
        anchor=args.anchor,
        predictions_sha=args.predictions_sha,
        calibration=lock["calibration"],
        **aggregate,
    )


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    for stage in ("legacy", "replay", "freeze", "predict", "score"):
        p = sub.add_parser(stage)
        p.add_argument("--out", required=True, type=Path)
        if stage == "freeze":
            p.add_argument("--inputs-sha", required=True)
            p.add_argument("--labels-sha", required=True)
        if stage in ("predict", "score"):
            p.add_argument("--lock", type=Path, required=True)
            p.add_argument("--anchor", required=True)
            p.add_argument("--inputs", type=Path, required=True)
        if stage == "score":
            p.add_argument("--labels", type=Path, required=True)
            p.add_argument("--predictions", type=Path, required=True)
            p.add_argument("--predictions-sha", required=True)
    args = parser.parse_args()
    try:
        print(_write(args.out, run(args)))
    except Exception as error:
        if args.stage in ("predict", "score"):
            raise SystemExit(
                f"private evaluation stopped ({type(error).__name__})"
            ) from None
        raise


if __name__ == "__main__":
    main()
