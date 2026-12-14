"""Fail on behavioral drift against the public study, including offsetting differences."""

from __future__ import annotations

import argparse
import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from dbe.archive import audit
from dbe.wire import digest

Row = dict[str, Any]


def projection(root: Path) -> Row:
    def read(name: str) -> Any:
        return json.loads((root / (name + ".json")).read_text(encoding="utf-8"))

    summary = read("comparison")
    streams = read("streams")
    witnesses = read("witnesses")
    if digest(streams) != summary.pop("hash_records"):
        raise ValueError("stream archive mismatch")
    if digest(witnesses) != summary["hash_witnesses"]:
        raise ValueError("witness mismatch")
    # Ignore only instrumentation, platform metadata and the digest of the
    # randomized envelope. The two complete archives are audited separately.
    for name in (
        "elapsed_seconds",
        "peak_rss_platform_units",
        "build_and_sign_ms",
        "system",
        "python",
    ):
        summary.pop(name)
    summary["archive"].pop("sha256")
    for name in ("candidates", "strategies"):
        for values in summary[name].values():
            values.pop("elapsed_ms")
    for stream in streams:
        for measures in (
            *stream["candidate_results"].values(),
            *stream["arms"]["strategies"],
        ):
            measures.pop("elapsed_ms")
    return {"streams": streams, "summary": summary}


def compare(base: Row, current: Row) -> Row:
    for old, new in zip(base["streams"], current["streams"], strict=True):
        if digest(old) != digest(new):
            raise ValueError(f"stream drift in {old['family']} seed {old['seed']}")
    if digest(base["summary"]) != digest(current["summary"]):
        raise ValueError("aggregate or witness drift")
    return {"streams": len(base["streams"]), "stable_sha256": digest(base)}


def records(root: Path) -> Iterator[Row]:
    with gzip.open(root / "executions.jsonl.gz", "rt", encoding="utf8") as file:
        for line in file:
            record = json.loads(line)
            if "release" in record:
                record["release"].pop("signature")
            else:
                run = record["result"]
                for key in ("id", "seal", "created_at", "environment"):
                    run.pop(key)
                run["metrics"].pop("elapsed_ms")
                for row in run["rows"]:
                    row["usage"].pop("elapsed_ms")
                    for attempt in row["attempts"]:
                        attempt.pop("elapsed_ms")
                        attempt.pop("invocation")
            yield record


def verify(base: Path, current: Path) -> Row:
    if base.samefile(current):
        raise ValueError("requires a fresh study")
    result = compare(projection(base), projection(current))
    for root in (base, current):
        manifest = json.loads((root / "comparison.json").read_bytes())["archive"]
        counts = audit(root / "executions.jsonl.gz", manifest)
    for i, (old, new) in enumerate(
        zip(records(base), records(current), strict=True), 1
    ):
        if digest(old) != digest(new):
            raise ValueError(f"release or run drift at archive line {i}")
    return dict(**result, **counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current", type=Path)
    print(
        json.dumps(
            verify(Path("evidence/study"), parser.parse_args().current), indent=2
        )
    )
