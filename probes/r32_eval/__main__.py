"""Offline R3.1/R3.2 paired evaluation with sealed intermediate results."""

import argparse
import gzip
import json
import platform
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from .corpus import HERE, encode, fingerprint, locked_material
from .grade import changes, score

ROOT = HERE.parents[1]
Row = dict[str, Any]


def manifest(root: Path) -> Row:
    paths = []
    for directory in ("dbe", "totem_bench", "probes/context_eval_next", "examples/sut"):
        paths.extend(
            p
            for p in (root / directory).rglob("*")
            if p.is_file() and p.suffix in {".py", ".json", ".sql", ".md"}
        )
    paths.extend(
        root / f
        for f in (
            "requirements.lock",
            "requirements-app.lock",
            "probes/__init__.py",
            "probes/check_e01.py",
        )
    )
    result = {
        p.relative_to(root).as_posix(): sha256(p.read_bytes()).hexdigest()
        for p in paths
    }
    for name in (
        "dbe/context_flow.py",
        "examples/sut/baselines.py",
        "dbe/context_fence.py",
        "dbe/paper_review.py",
        "probes/context_eval_next/predict.py",
    ):
        if name not in result:
            raise ValueError("incomplete checkout")
    return result


def audit_files(*, initial: bool = False) -> Row:
    current = {
        p.name: sha256(p.read_bytes()).hexdigest()
        for p in HERE.iterdir()
        if p.is_file() and p.suffix in {".py", ".md", ".json"}
    }

    if initial:
        current["__main__.py"] = sha256(
            (ROOT / "engineering/R32_F_initial_runner.py.txt").read_bytes()
        ).hexdigest()
    else:
        for path in (HERE / "verify_archive").glob("*.py"):
            current["verify_archive/" + path.name] = sha256(
                path.read_bytes()
            ).hexdigest()
    return current


def save(path: Path, obj: Any) -> str:
    data = encode(obj)
    if path.suffix == ".gz":
        data = gzip.compress(data, compresslevel=6, mtime=0)
    with path.open("xb") as f:
        f.write(data)
    return sha256(data).hexdigest()


def read(path: Path, pin: str) -> Any:
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError(f"artifact changed: {path.name}")
    return json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)


def stable(x: Any) -> Any:
    if isinstance(x, list):
        return [stable(r) for r in x]
    if isinstance(x, dict):
        return {k: stable(v) for k, v in x.items() if not k.endswith("_ms")}
    return x


def freeze(roots: dict[str, Path], inputs: list[Row], labels: list[Row]) -> Row:
    policies = {k: manifest(p) for k, p in roots.items()}
    if "dbe/exam.py" not in policies["candidate"]:
        raise ValueError("expected R3.2 first-round module")
    if "baseline" in policies and fingerprint(policies["baseline"]) != BASELINE_DIGEST:
        raise ValueError("expected original R3.1 source (79d397f)")
    return dict(
        schema="F32/1",
        python=platform.python_version(),
        inputs=fingerprint(inputs),
        labels=fingerprint(labels),
        policies=policies,
        evaluator=audit_files(),
    )


def aggregate(out: Path, anchor: str, roots: dict[str, Path]) -> Row:
    initial = not roots and anchor == FIRST_PREDICTIONS
    pins = read(out / "predictions.json", anchor)
    lock = read(out / "lock.json", pins["lock"])
    inputs, labels = locked_material()
    if (
        lock["inputs"] != fingerprint(inputs)
        or lock["labels"] != fingerprint(labels)
        or lock["evaluator"] != audit_files(initial=initial)
        or set(pins["runs"]) != set(lock["policies"])
        or set(pins["runs"]) not in ({"baseline", "candidate"}, {"candidate"})
    ):
        raise ValueError("experiment drift")
    if "baseline" in lock["policies"] and fingerprint(lock["policies"]["baseline"]) != (
        FIRST_BASELINE_DIGEST if initial else BASELINE_DIGEST
    ):
        raise ValueError("baseline differs from release")
    for name, root in roots.items():
        if lock["policies"][name] != manifest(root):
            raise ValueError("release changed")
    report: Row = dict(
        schema="F32/1", prediction_lock=anchor, production_approved=False
    )
    scores = {}
    for name, pin in pins["runs"].items():
        data = read(out / f"{name}.json.gz", pin["file"])
        if fingerprint(stable(data)) != pin["stable"]:
            raise ValueError("inconsistent prediction digest")
        report[name], rows, natural = score(inputs, labels, data)
        scores[name] = (rows, natural)
        report[name]["source_digest"] = fingerprint(lock["policies"][name])
        report[name]["stable_prediction_digest"] = pin["stable"]
    if "baseline" in scores:
        b, c = scores["baseline"], scores["candidate"]
        report["candidate_minus_baseline"] = dict(
            same_pool=changes(b[0], c[0], ("multi", "single", "hard")),
            natural=changes(b[1], c[1], ("multi", "single")),
        )
    return report


def run(out: Path, roots: dict[str, Path]) -> Row:
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    inputs, labels = locked_material()
    lock = freeze(roots, inputs, labels)
    stamps: Row = dict(lock=save(out / "lock.json", lock), runs={})
    for name, root in roots.items():
        raw = subprocess.run(
            [sys.executable, "-I", "-B", str(HERE / "worker.py"), str(root)],
            input=encode(inputs),
            stdout=subprocess.PIPE,
            check=True,
            cwd=root,
        ).stdout
        data = json.loads(raw)
        stamps["runs"][name] = dict(
            file=save(out / f"{name}.json.gz", data), stable=fingerprint(stable(data))
        )
    if freeze(roots, inputs, labels) != lock:
        raise ValueError("frozen policy or evaluator changed during predictions")
    pin = save(out / "predictions.json", stamps)
    print("prediction_digest", pin, flush=True)
    report = aggregate(out, pin, roots)
    if freeze(roots, inputs, labels) != lock:
        raise ValueError("policy or evaluator changed during scoring")
    save(out / "summary.json", report)
    return report


def main() -> None:
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("action", choices=("run", "verify", "verify-archive"))
    cmd.add_argument("--baseline", type=Path)
    cmd.add_argument("--out", type=Path, required=True)
    cmd.add_argument("--prediction-digest")
    cmd.add_argument("--summary-digest")
    cmd.add_argument("--require-production", action="store_true")
    args = cmd.parse_args()
    roots = {}
    if args.baseline:
        roots["baseline"] = args.baseline.resolve(strict=True)
    roots["candidate"] = ROOT.resolve()
    if args.action == "run":
        result = run(args.out, roots)
    elif args.action == "verify-archive":
        from .verify_archive.__main__ import verify

        if not args.prediction_digest or not args.summary_digest or args.baseline:
            cmd.error(
                "verify-archive requires both historical digests and no baseline tree"
            )
        result = verify(args.out, args.prediction_digest, args.summary_digest)
        print("verified_historical_scores_only")
    else:
        if not args.prediction_digest:
            cmd.error("verify requires --prediction-digest from the original run")
        result = aggregate(args.out, args.prediction_digest, roots)
        if (args.out / "summary.json").read_bytes() != encode(result):
            raise ValueError("report differs from sealed data")
    print("summary_digest", fingerprint(result))
    print("candidate_blockers", json.dumps(result["candidate"]["blockers"]))
    if args.require_production and not result["production_approved"]:
        raise SystemExit(3)


FIRST_PREDICTIONS = "2efa1469b3ee16c054157034a6fc437b78ebb022f157dfe5503df73021d7a9c8"
BASELINE_DIGEST = "8e8a560fa7eddd119f7236ac1145f8c6c8fa8c2fcc59e481b68e5993ea1bb14d"
FIRST_BASELINE_DIGEST = (
    "bc22b35f23189e37719bfa4d5af6e134a232ee23bebfb0ef952ba416916e2b17"
)

if __name__ == "__main__":
    main()
